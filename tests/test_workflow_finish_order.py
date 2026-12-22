"""A run says "done" only when its result can be read.

Pages poll /api/status/<job_id> and open the result the moment it says done, and the result
routes find the report through the run row. So workflow_chassis.close_run records the row
and renders the PDF BEFORE it marks the job done (or failed), for the report team and for
the linear workflows alike.

These tests hold the finish step open and look at the job from the outside meanwhile, so
they do not depend on timing. Hermetic: the writer model is faked, no network.
"""
import csv
import datetime
import io
import os
import sys
import threading
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import (  # noqa: E402
    ar_orchestrator, cash_position_orchestrator, config, crossborder_orchestrator, db,
    market_intel_engine, market_intel_orchestrator, market_intel_search,
    metrics_store as ms, orchestrator, pdf_report, settlement_orchestrator,
    workflow_chassis)
from agent_team.customers import CustomerStore  # noqa: E402
from agent_team.memory import SharedMemory  # noqa: E402
from agent_team.models import RUN_FAILED, RUN_SUCCEEDED  # noqa: E402

TODAY = datetime.date(2026, 6, 22)
WAIT = 20       # seconds before a stuck run fails the test; never slept through


# ---------------------------------------------------------------------------
# Fixtures + helpers
# ---------------------------------------------------------------------------
class _FakeRouter:
    def __init__(self, cost_listener=None, **k):
        self.cost_listener = cost_listener

    def complete(self, **kw):
        return "# 报告\n\n## 核心结论\n- 本期数据已核对。\n"

    def complete_with_tools(self, **kw):
        return self.complete(**kw)


@pytest.fixture
def client(tmp_path, monkeypatch):
    db.init_db(str(tmp_path / "brain.db"))
    monkeypatch.setattr(app, "UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setattr(app, "MEMORY_DIR", str(tmp_path / "mem"))
    monkeypatch.setattr(app, "OUTPUT_DIR", str(tmp_path / "outputs"))
    monkeypatch.setattr(ms, "UPLOADS_DIR", str(tmp_path / "company_uploads"))
    monkeypatch.setattr(ms, "REPORTS_DIR", str(tmp_path / "reports"))
    for module in (orchestrator, settlement_orchestrator, ar_orchestrator,
                   cash_position_orchestrator, market_intel_orchestrator):
        monkeypatch.setattr(module, "ModelRouter", _FakeRouter)
    store = CustomerStore()
    store.create_account(name="boss", email="boss@co.com", password="pw")
    monkeypatch.setattr(app, "CUSTOMERS", store)
    c = app.app.test_client()
    with c.session_transaction() as sess:
        sess["customer_id"] = store.find_by_email("boss@co.com")["id"]
    return c


class _Hold:
    """Stops the run inside `module.name` until the test lets it go on."""

    def __init__(self, monkeypatch, module, name):
        self.name, self._entered, self._go = name, threading.Event(), threading.Event()
        real = getattr(module, name)

        def held(*args, **kwargs):
            self._entered.set()
            self._go.wait(WAIT)
            return real(*args, **kwargs)
        monkeypatch.setattr(module, name, held)

    def reached(self):
        assert self._entered.wait(WAIT), f"the run never reached {self.name}"

    def release(self):
        self._go.set()


def _status(client, job_id):
    return client.get(f"/api/status/{job_id}").get_json()["status"]


def _wait_finished(client, job_id):
    end = time.monotonic() + WAIT
    while time.monotonic() < end:
        snap = client.get(f"/api/status/{job_id}").get_json()
        if snap["status"] in ("done", "error"):
            return snap
        time.sleep(0.01)
    raise AssertionError("the run never finished")


def _csv(header, *rows):
    buf = io.StringIO()
    csv.writer(buf).writerows([header, *rows])
    return io.BytesIO(buf.getvalue().encode("utf-8")), "f.csv"


def _raise(error):
    def boom(*args, **kwargs):
        raise error
    return boom


# ---------------------------------------------------------------------------
# Every workflow: how to start it, and how to make its work fail
# ---------------------------------------------------------------------------
def _start_report(client, monkeypatch):
    return client.post("/api/run", content_type="multipart/form-data", data={
        "goal": "生成上周经营周报", "files": _csv(["日期", "销售额"], ["2026-06-01", "100"])})


def _start_recon(client, monkeypatch):
    return client.post("/api/recon/run", content_type="multipart/form-data", data={
        "platform_key": "generic", "period": "2026-06",
        "platform_file": _csv(
            ["交易时间", "交易号", "商户订单号", "状态", "订单金额", "结算金额", "手续费"],
            ["2026-06-01", "WX1", "M1", "SUCCESS", "100.00", "100.00", "0.60"]),
        "bank_file": _csv(["交易日期", "收入金额"], ["2026-06-03", "99.40"]),
        "ledger_file": _csv(["商户订单号", "下单时间", "订单金额"],
                            ["M1", "2026-06-01", "100.00"])})


def _start_ar(client, monkeypatch):
    return client.post("/api/ar/run", content_type="multipart/form-data", data={
        "format_key": "通用", "period": "2026-06",
        "invoices_file": _csv(["发票号", "客户编号", "客户名称", "到期日", "金额"],
                              ["INV1", "C1", "甲公司", "2026-05-01", "5000"]),
        "payments_file": _csv(["流水号", "客户编号", "收款日期", "收款金额"],
                              ["P9", "C2", "2026-06-30", "100"])})


def _start_threeflow(client, monkeypatch):
    return client.post("/api/crossborder/threeflow/run", content_type="multipart/form-data",
                       data={
        "period": "2026-06",
        "orders_file": _csv(["订单号", "卖方", "买方", "金额", "币种", "数量", "日期"],
                            ["O1", "甲公司", "海外客户", "1000", "USD", "10", "2026-06-10"]),
        "receipts_file": _csv(["订单号", "收款主体", "收款金额", "币种", "收款日期"],
                              ["O1", "甲公司", "1000", "USD", "2026-06-20"]),
        "customs_file": _csv(["报关单号", "订单号", "经营单位", "成交金额", "数量", "报关日期"],
                             ["BG1", "O1", "甲公司", "1000", "10", "2026-06-12"]),
        "invoices_file": _csv(["发票号", "订单号", "销售方", "价税合计", "数量", "开票日期"],
                              ["FP1", "O1", "甲公司", "1000", "10", "2026-06-11"])})


def _start_cash(client, monkeypatch):
    client.post("/api/cash/settings", json={
        "assumptions": {"buffer_cny": 50000},
        "manual_inputs": {"opening_balances": {"CNY": 30000, "USD": 0}}})
    return client.post("/api/cash/run", json={})


def _start_market_intel(client, monkeypatch):
    watch = {"platforms": ["amazon"], "markets": ["US"], "category": "家居"}
    client.post("/api/market-intel/watchlist", json=watch)
    monkeypatch.setenv("MI_SEARCH_BACKEND", "mock")
    monkeypatch.setattr(config, "current_date_str", lambda: TODAY.isoformat())
    monkeypatch.setattr(market_intel_search, "_MOCK_RESULTS", lambda q: [
        {"title": "运费回落", "url": "https://www.customs.gov.cn/b", "snippet": "下降。",
         "publish_date": "2026-06-21", "source_name": "customs.gov.cn"}])
    pool = market_intel_engine.collect_daily_intel([dict(watch, keywords=[])], today=TODAY)
    ms.upsert_mi_pool(pool["period_label"], pool)
    return client.post("/api/market-intel/run")


# name -> (start the run, its result route, the step that fails as (owner, attribute))
WORKFLOWS = {
    "report": (_start_report, "/api/reports/%s", (orchestrator.Orchestrator, "_make_plan")),
    "recon": (_start_recon, "/api/recon/result/%s",
              (settlement_orchestrator.SettlementOrchestrator, "_reconcile")),
    "ar": (_start_ar, "/api/ar/result/%s", (ar_orchestrator.AROrchestrator, "_compute")),
    "threeflow": (_start_threeflow, "/api/crossborder/threeflow/result/%s",
                  (crossborder_orchestrator.REGISTRY["threeflow"], "run")),
    "cash": (_start_cash, "/api/cash/result/%s",
             (cash_position_orchestrator.CashPositionOrchestrator, "_compute")),
    "market_intel": (_start_market_intel, "/api/market-intel/result/%s",
                     (market_intel_orchestrator.MarketIntelOrchestrator, "_personalize")),
}


def _start(client, monkeypatch, workflow):
    res = WORKFLOWS[workflow][0](client, monkeypatch)
    assert res.status_code == 200, res.get_data(as_text=True)
    return res.get_json()["job_id"]


# ---------------------------------------------------------------------------
# Through the routes, as a page sees it
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("workflow", WORKFLOWS)
def test_done_is_shown_only_once_the_result_can_be_read(client, monkeypatch, workflow):
    row = _Hold(monkeypatch, ms, "finish_run")
    pdf = _Hold(monkeypatch, pdf_report, "build_report_pdf")
    job_id = _start(client, monkeypatch, workflow)

    row.reached()
    assert _status(client, job_id) == "running"     # the run row is not written yet
    row.release()

    pdf.reached()
    assert _status(client, job_id) == "running"     # there is no PDF to download yet
    pdf.release()

    snap = _wait_finished(client, job_id)
    assert snap["status"] == "done", snap
    out = client.get(WORKFLOWS[workflow][1] % snap["run_id"]).get_json()
    assert out["status"] == RUN_SUCCEEDED and out["finished_at"]
    assert out["final_report"] and out["final_report"] == snap["final_report"]
    assert out["download_url"] == f"/api/reports/{snap['run_id']}/download"


@pytest.mark.parametrize("error", [ValueError("文件无法识别"), RuntimeError("disk full")],
                         ids=["bad_file", "crash"])
@pytest.mark.parametrize("workflow", WORKFLOWS)
def test_a_failure_is_shown_only_once_the_run_row_says_so(client, monkeypatch, workflow, error):
    owner, step = WORKFLOWS[workflow][2]
    patch = monkeypatch.setitem if isinstance(owner, dict) else monkeypatch.setattr
    patch(owner, step, _raise(error))
    row = _Hold(monkeypatch, ms, "finish_run")
    job_id = _start(client, monkeypatch, workflow)

    row.reached()
    assert _status(client, job_id) == "running"
    row.release()

    snap = _wait_finished(client, job_id)
    assert snap["status"] == "error" and str(error) in snap["error"]
    assert not snap["final_report"]
    out = client.get(WORKFLOWS[workflow][1] % snap["run_id"]).get_json()
    assert out["status"] == RUN_FAILED
    assert not out.get("final_report") and out["has_pdf"] is False


# ---------------------------------------------------------------------------
# The shared finish step on its own
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("outcome, shown", [({"final": "# 报告"}, "done"),
                                            ({"error": "出错了"}, "error")])
def test_a_run_row_that_cannot_be_written_never_leaves_the_page_waiting(
        tmp_path, monkeypatch, outcome, shown):
    monkeypatch.setattr(ms, "finish_run", _raise(RuntimeError("database is locked")))
    memory = SharedMemory("job1", store_dir=str(tmp_path))
    memory.set_status("running")
    workflow_chassis.finish_workflow_run(
        memory, None, 7, RUN_SUCCEEDED if shown == "done" else RUN_FAILED,
        report_title="报告", **outcome)
    assert memory.snapshot()["status"] == shown
