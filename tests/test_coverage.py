"""
test_coverage.py — daily operator, step 1: every problem carries its own date, and every
engine run records what its input files actually cover.

  - coverage helpers: date ranges from parsed rows, row counts, kinds, ref dating;
  - each engine (对账, 应收, 三流合一, 退税, 发票审核, 无票免税) stamps `event_date` on its
    exceptions and attaches a `coverage` block (应收 = a complete list as of its as-of
    date; the rest = date ranges);
  - file digests identify the same upload even when it is encrypted at rest;
  - upload_coverage persistence: replaced on re-save, scoped per company, and a
    bookkeeping failure never fails the run;
  - a fresh SQLite boot creates the three new tables.

Hermetic: no network, no model calls.

    .venv/bin/python -m pytest tests/test_coverage.py -v
"""
import hashlib
import os
import sys
from datetime import date

import pytest
import sqlalchemy as sa

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from agent_team import ar_aging_engine as ar  # noqa: E402
from agent_team import ar_templates  # noqa: E402
from agent_team import (coverage, crypto, db, invoice_audit_engine, metrics_store,  # noqa: E402
                        operator_items, rebate_engine, settlement_engine,
                        settlement_templates, threeflow_engine, vatexempt_engine,
                        workflow_chassis)
from agent_team.models import RUN_KIND_RECON  # noqa: E402

RECON_PACK = settlement_templates.load_pack("generic")
AR_PACK = ar_templates.load_pack("通用")


@pytest.fixture
def fresh_db(tmp_path):
    db.init_db(str(tmp_path / "brain.db"))
    yield


def _company(email="boss@corp.com"):
    cid = metrics_store.get_or_create_company(email, company_name="Acme")
    return cid, metrics_store.create_run(cid, "对账", kind=RUN_KIND_RECON)


# ---------------------------------------------------------------------------
# 1. The helpers
# ---------------------------------------------------------------------------
def test_role_coverage_spans_parsed_dates_only():
    rows = [{"d": date(2026, 6, 9)}, {"d": None}, {"d": date(2026, 6, 2)}, "not a row"]
    cov = coverage.role_coverage("bank", rows, ("d",), file="bank.csv")
    assert cov == {"role": "bank", "file": "bank.csv", "date_from": "2026-06-02",
                   "date_to": "2026-06-09", "row_count": 3, "dated_rows": 2, "digest": None}
    # a raw row count (export lines before grouping) overrides the normalized count
    assert coverage.role_coverage("platform", rows, ("d",), row_count=40)["row_count"] == 40


def test_role_coverage_uses_first_present_date_field():
    rows = [{"issue": None, "due": date(2026, 7, 1)}, {"issue": date(2026, 5, 1),
                                                       "due": date(2026, 6, 1)}]
    cov = coverage.role_coverage("invoices", rows, ("issue", "due"))
    assert (cov["date_from"], cov["date_to"]) == ("2026-05-01", "2026-07-01")


def test_build_drops_empty_files_and_rejects_unknown_kind():
    files = [coverage.role_coverage("a", [{"d": date(2026, 6, 1)}], ("d",)),
             coverage.role_coverage("b", [], ("d",))]
    cov = coverage.build(coverage.KIND_COMPLETE, files, as_of=date(2026, 6, 30))
    assert [f["role"] for f in cov["files"]] == ["a"]
    assert cov["kind"] == "complete" and cov["as_of"] == "2026-06-30"
    with pytest.raises(ValueError):
        coverage.build("rolling", files)


def test_stamp_event_dates_prefers_earlier_roles_and_leaves_refless_items_undated():
    rows = {"orders": [{"ref": "O1", "date": date(2026, 6, 1)}],
            "receipts": [{"ref": "O1", "date": date(2026, 6, 20)},
                         {"ref": "O2", "date": date(2026, 6, 21)}]}
    exc = [{"ref": "O1"}, {"ref": "O2"}, {"ref": ""}, {"ref": None}, {"ref": "O9"}]
    coverage.stamp_event_dates(exc, rows, role_order=("orders", "receipts"))
    assert [e["event_date"] for e in exc] == ["2026-06-01", "2026-06-21", None, None, None]


# ---------------------------------------------------------------------------
# 2. Every engine dates its problems and records its coverage
# ---------------------------------------------------------------------------
_PLAT = [
    {"交易时间": "2026-06-01", "交易号": "WX1", "商户订单号": "M1", "状态": "SUCCESS",
     "订单金额": "100.00", "结算金额": "100.00", "手续费": "0.60"},
    {"交易时间": "2026-06-04", "交易号": "WX3", "商户订单号": "M3", "状态": "SUCCESS",
     "订单金额": "50.00", "结算金额": "50.00", "手续费": "0.30"},
]
_BANK = [{"交易日期": "2026-06-03", "收入金额": "99.40"},
         {"交易日期": "2026-06-07", "收入金额": "10.00"}]
_LEDGER = [{"商户订单号": "M1", "下单时间": "2026-06-01", "订单金额": "100.00"},
           {"商户订单号": "M2", "下单时间": "2026-06-02", "订单金额": "80.00"}]


def test_settlement_exceptions_carry_their_transaction_date():
    r = settlement_engine.reconcile_records(
        {"platform": _PLAT, "bank": _BANK, "ledger": _LEDGER}, RECON_PACK)
    by_ref = {(e["ledger_ref"] or e["platform_ref"]): e for e in r["exceptions"]
              if e["layer"] == "L1"}
    assert by_ref["M2"]["event_date"] == "2026-06-02"     # in the ledger, not on platform
    assert by_ref["M3"]["event_date"] == "2026-06-04"     # on platform, not in the ledger
    residual = [e for e in r["exceptions"] if e["layer"] == "L3"]
    assert residual and all(e["event_date"] is None for e in residual)  # an aggregate


def test_settlement_coverage_is_a_date_range_per_file():
    r = settlement_engine.reconcile_records(
        {"platform": _PLAT, "bank": _BANK, "ledger": _LEDGER}, RECON_PACK,
        file_names={"platform": "wx.csv", "bank": "bank.csv"})
    cov = r["coverage"]
    assert cov["kind"] == "range" and cov["as_of"] is None
    files = {f["role"]: f for f in cov["files"]}
    assert (files["platform"]["date_from"], files["platform"]["date_to"]) == \
        ("2026-06-01", "2026-06-04")
    assert files["platform"]["file"] == "wx.csv" and files["platform"]["row_count"] == 2
    assert (files["bank"]["date_from"], files["bank"]["date_to"]) == ("2026-06-03", "2026-06-07")
    assert files["ledger"]["row_count"] == 2


def test_settlement_without_a_ledger_records_only_the_files_it_had():
    r = settlement_engine.reconcile_records(
        {"platform": _PLAT, "bank": _BANK, "ledger": []}, RECON_PACK)
    assert [f["role"] for f in r["coverage"]["files"]] == ["platform", "bank"]


def _inv(no, cust, gross, *, issue="", due=""):
    return {"发票号": no, "客户编号": cust, "客户名称": cust, "开票日期": issue,
            "到期日": due, "账期天数": "", "金额": str(gross), "备注": ""}


def _pay(no, cust, amount, *, pay_date="2026-06-05", ref=""):
    return {"流水号": no, "客户编号": cust, "收款日期": pay_date,
            "收款金额": str(amount), "对应发票号": ref}


def test_ar_is_a_complete_list_and_invoices_are_dated_by_due_date():
    r = ar.aging_from_records(
        {"invoices": [_inv("I1", "C1", 1000, issue="2026-03-01", due="2026-03-31"),
                      _inv("I2", "C2", 500, issue="2026-06-01", due="2026-07-01")],
         "payments": [_pay("P9", "C9", 300)],            # orphan cash → customer-level flag
         "customers": []},
        AR_PACK, as_of="2026-06-30")
    inv_items = [e for e in r["exceptions"] if e["invoice_ref"]]
    assert [(e["invoice_ref"], e["event_date"]) for e in inv_items] == [("I1", "2026-03-31")]
    cust_items = [e for e in r["exceptions"] if not e["invoice_ref"]]
    assert cust_items and all(e["event_date"] is None for e in cust_items)

    cov = r["coverage"]
    assert cov["kind"] == "complete" and cov["as_of"] == "2026-06-30"
    files = {f["role"]: f for f in cov["files"]}
    assert set(files) == {"invoices", "payments"}          # no customer master uploaded
    assert (files["invoices"]["date_from"], files["invoices"]["date_to"]) == \
        ("2026-03-01", "2026-06-01")


def _tf_order(ref, d="2026-06-10"):
    return {"订单号": ref, "卖方": "甲公司", "买方": "客户", "金额": "1000",
            "币种": "USD", "数量": "10", "日期": d}


def _tf_customs(ref, d="2026-06-12"):
    return {"报关单号": "BG" + ref, "订单号": ref, "经营单位": "甲公司",
            "成交金额": "1000", "数量": "10", "报关日期": d}


def _tf_invoice(ref, d="2026-06-11"):
    return {"发票号": "FP" + ref, "订单号": ref, "销售方": "甲公司",
            "价税合计": "1000", "数量": "10", "开票日期": d}


def test_threeflow_dates_problems_by_order_and_records_uploaded_flows():
    out = threeflow_engine.check_records({
        "orders": [_tf_order("O1")], "receipts": [],
        "customs": [_tf_customs("O1"), _tf_customs("O2", "2026-06-15")],
        "invoices": [_tf_invoice("O1")], "logistics": []})
    dates = {e["ref"]: e["event_date"] for e in out["exceptions"]}
    assert dates == {"O1": "2026-06-10", "O2": "2026-06-15"}  # O2 has no order: customs date
    assert out["coverage"]["kind"] == "range"
    assert [f["role"] for f in out["coverage"]["files"]] == ["orders", "customs", "invoices"]


def test_threeflow_dates_by_orders_imported_from_recon_without_counting_them_as_a_file():
    ctx = {"orders_from_recon": [{"ref": "O1", "amount": 1000, "date": "2026-06-02"}]}
    out = threeflow_engine.check_records({
        "orders": [], "receipts": [], "customs": [_tf_customs("O1")],
        "invoices": [_tf_invoice("O1")], "logistics": []}, context=ctx)
    assert {e["event_date"] for e in out["exceptions"]} == {"2026-06-02"}
    assert "orders" not in [f["role"] for f in out["coverage"]["files"]]


def test_rebate_dates_by_customs_and_leaves_aggregate_lines_undated():
    out = rebate_engine.check_records({
        "input_invoices": [],
        "exports": [{"报关单号": "BG1", "订单号": "O1", "出口额": "1000", "退税率": "13%",
                     "货物名称": "货物", "报关日期": "2026-06-10"}],
        "receipts": [{"订单号": "O2", "收汇金额": "10", "已结汇金额": "10",
                      "结汇日期": "2026-06-20"}]})
    missing = [e for e in out["exceptions"] if e["cause"] == "收汇缺失"]
    assert [e["event_date"] for e in missing] == ["2026-06-10"]
    assert all(e["event_date"] is None for e in out["exceptions"] if not e["ref"])
    assert [f["role"] for f in out["coverage"]["files"]] == ["exports", "receipts"]


def test_invoice_audit_dates_by_invoice_date():
    inv = {"发票号": "F1", "发票代码": "ABC", "发票类型": "普票", "购方名称": "甲公司",
           "购方税号": "X", "销售方": "供应商", "价税合计": "1130", "税额": "130",
           "税率": "13%", "开票日期": "2026-06-08", "票面状态": "正常", "查验结果": "一致"}
    out = invoice_audit_engine.check_records({"invoices": [inv], "sales": []})
    assert out["exceptions"] and {e["event_date"] for e in out["exceptions"]} == {"2026-06-08"}
    assert out["coverage"]["files"][0]["date_from"] == "2026-06-08"


def test_vatexempt_dates_unregistered_exports():
    out = vatexempt_engine.check_records({
        "exports": [{"出口单号": "E1", "出口额": "1000", "综服平台登记": "否",
                     "出口日期": "2026-06-10"}],
        "cost_invoices": []})
    unregistered = [e for e in out["exceptions"] if e["cause"] == "未登记综服平台"]
    assert [e["event_date"] for e in unregistered] == ["2026-06-10"]
    assert all(e["event_date"] is None for e in out["exceptions"] if not e["ref"])


# ---------------------------------------------------------------------------
# 3. Digests identify the same upload, encrypted or not
# ---------------------------------------------------------------------------
_CSV = ("交易时间,交易号,商户订单号,状态,订单金额,结算金额,手续费\n"
        "2026-06-01,WX1,M1,SUCCESS,100.00,100.00,0.60\n").encode("utf-8")
_BANK_CSV = "交易日期,收入金额\n2026-06-03,99.40\n".encode("utf-8")


def _files(tmp_path, tag):
    plat, bank = tmp_path / f"plat_{tag}.csv", tmp_path / f"bank_{tag}.csv"
    plat.write_bytes(_CSV)
    bank.write_bytes(_BANK_CSV)
    return {"platform": (str(plat), "plat.csv"), "bank": (str(bank), "bank.csv")}


def test_digest_is_the_plaintext_sha256(tmp_path):
    r = settlement_engine.run_settlement(_files(tmp_path, "a"), RECON_PACK)
    digests = {f["role"]: f["digest"] for f in r["coverage"]["files"]}
    assert digests["platform"] == hashlib.sha256(_CSV).hexdigest()
    assert digests["bank"] == hashlib.sha256(_BANK_CSV).hexdigest()


def test_same_upload_has_the_same_digest_even_when_encrypted(tmp_path, monkeypatch):
    from cryptography.fernet import Fernet
    monkeypatch.setenv("FERNET_KEYS", Fernet.generate_key().decode())
    first, second = _files(tmp_path, "a"), _files(tmp_path, "b")
    for spec in (*first.values(), *second.values()):
        crypto.encrypt_file_in_place(spec[0])
    with open(first["platform"][0], "rb") as a, open(second["platform"][0], "rb") as b:
        assert a.read() != b.read()                       # Fernet ciphertext differs
    d1 = settlement_engine.run_settlement(first, RECON_PACK)["coverage"]["files"]
    d2 = settlement_engine.run_settlement(second, RECON_PACK)["coverage"]["files"]
    assert [f["digest"] for f in d1] == [f["digest"] for f in d2]
    assert d1[0]["digest"] == hashlib.sha256(_CSV).hexdigest()


# ---------------------------------------------------------------------------
# 4. Persistence
# ---------------------------------------------------------------------------
def _cov(date_to="2026-06-07"):
    return {"kind": "range", "as_of": None, "files": [
        {"role": "platform", "file": "wx.csv", "date_from": "2026-06-01",
         "date_to": "2026-06-04", "row_count": 2, "dated_rows": 2, "digest": "a" * 64},
        {"role": "bank", "file": "bank.csv", "date_from": "2026-06-03",
         "date_to": date_to, "row_count": 2, "dated_rows": 2, "digest": None}]}


def test_save_upload_coverage_replaces_the_runs_rows(fresh_db):
    cid, run_id = _company()
    assert operator_items.save_upload_coverage(cid, run_id, "settlement", _cov()) == 2
    assert operator_items.save_upload_coverage(cid, run_id, "settlement",
                                               _cov("2026-06-09")) == 2
    rows = operator_items.list_upload_coverage(cid, run_id=run_id)
    assert [(r["role"], r["date_to"]) for r in rows] == [("platform", "2026-06-04"),
                                                         ("bank", "2026-06-09")]
    assert rows[0]["digest"] == "a" * 64 and rows[0]["coverage_kind"] == "range"


def test_save_upload_coverage_stores_a_complete_list_as_of_date(fresh_db):
    cid, run_id = _company()
    cov = {"kind": "complete", "as_of": "2026-06-30", "files": [
        {"role": "invoices", "date_from": "2026-03-01", "date_to": "2026-06-01",
         "row_count": 2, "dated_rows": 2}]}
    operator_items.save_upload_coverage(cid, run_id, "ar", cov)
    (row,) = operator_items.list_upload_coverage(cid, source_kind="ar")
    assert row["coverage_kind"] == "complete" and row["as_of"] == "2026-06-30"


def test_upload_coverage_is_scoped_per_company(fresh_db):
    a, run_a = _company("a@corp.com")
    b, _ = _company("b@corp.com")
    operator_items.save_upload_coverage(a, run_a, "settlement", _cov())
    assert operator_items.list_upload_coverage(b) == []
    assert len(operator_items.list_upload_coverage(a)) == 2


def test_save_upload_coverage_rejects_unknown_kinds(fresh_db):
    cid, run_id = _company()
    with pytest.raises(ValueError):
        operator_items.save_upload_coverage(cid, run_id, "payroll", _cov())
    with pytest.raises(ValueError):
        operator_items.save_upload_coverage(cid, run_id, "settlement",
                                            {**_cov(), "kind": "rolling"})


class _Memory:
    def __init__(self):
        self.lines = []

    def log(self, agent, text, type="info"):
        self.lines.append((type, text))


def test_a_coverage_failure_is_logged_and_never_raised(fresh_db, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("disk full")
    monkeypatch.setattr(operator_items, "save_upload_coverage", boom)
    mem = _Memory()
    workflow_chassis.save_coverage(mem, 1, 2, "settlement", {"coverage": _cov()})
    assert mem.lines == [("info", "文件覆盖范围未能记录（RuntimeError）。")]


def test_settlement_run_records_its_coverage(fresh_db, tmp_path, monkeypatch):
    from agent_team import settlement_orchestrator
    from agent_team.memory import SharedMemory

    class _Router:
        def __init__(self, cost_listener=None, **kwargs):
            self.cost_listener = cost_listener

        def complete(self, **kwargs):
            return "# 对账报告\n\n## 核心结论\n- 应收 ¥100.00【1】。\n"

    monkeypatch.setattr(metrics_store, "REPORTS_DIR", str(tmp_path / "reports"))
    cid, run_id = _company()
    mem = SharedMemory("jobcov", store_dir=str(tmp_path / "mem"), goal="对账")
    settlement_orchestrator.SettlementOrchestrator(
        mem, _files(tmp_path, "run"), platform_key="generic", period_label="2026-06",
        llm=_Router(), company_id=cid, run_id=run_id).run()
    rows = operator_items.list_upload_coverage(cid, run_id=run_id)
    assert {r["role"] for r in rows} == {"platform", "bank"}
    assert all(r["source_kind"] == "settlement" and r["digest"] for r in rows)


# ---------------------------------------------------------------------------
# 5. Schema
# ---------------------------------------------------------------------------
def test_fresh_sqlite_boot_creates_the_operator_tables(tmp_path):
    path = tmp_path / "boot.db"
    db.init_db(str(path))
    tables = set(sa.inspect(sa.create_engine(f"sqlite:///{path}")).get_table_names())
    assert {"upload_coverage", "operator_items", "operator_item_events"} <= tables
