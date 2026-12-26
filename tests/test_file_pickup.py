"""
test_file_pickup.py — 自动收取文件: exports dropped into one folder run by themselves.

  - safety: off by default, only the account's own folder, links and other files ignored,
    the seller's files left exactly as they are, and never a model call or a 催收 draft;
  - recognition: every documented export, a purchase list told from a sales list, and a
    file that could be two things held back;
  - which files run together: today's wait for today's others, a run waits for a file the
    last one used, weekly files serve daily ones, an old month and a re-export fit in, and
    two shops are never mixed;
  - never twice: the same files, a file uploaded by hand, a failed combination, two checks
    at once, and a run cut short;
  - the setting, its routes, the 定时任务 job and the page's text.

Hermetic: files in a temp folder, no network, and any model router raises.

    .venv/bin/python -m pytest tests/test_file_pickup.py -v
"""
import csv
import io
import os
import sys
from datetime import date, datetime, timedelta

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import (ar_orchestrator, crypto, db, file_pickup as fp,  # noqa: E402
                        metrics_store as ms, operator_items, operator_today,
                        settlement_orchestrator, workflow_chassis, workflow_fusion)
from agent_team.customers import CustomerStore  # noqa: E402
from agent_team.models import (RUN_FAILED, RUN_RUNNING, RUN_SUCCEEDED,  # noqa: E402
                               DunningMessage, Run, ScheduledJob, UploadCoverage)

A, B = "a@corp.com", "b@corp.com"
TODAY = operator_items.business_today()
DAY = 86400


def iso(n):
    """The date n days ago."""
    return (TODAY - timedelta(days=n)).isoformat()


@pytest.fixture
def shop(tmp_path, monkeypatch):
    """A signed-in seller with the pickup on, an empty folder, and no model to call."""
    db.init_db(str(tmp_path / "brain.db"))
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.delenv("PICKUP_DIR", raising=False)
    store = CustomerStore()
    store.create_account(name="a", email=A, password="password1")
    monkeypatch.setattr(app, "CUSTOMERS", store)

    def no_model(*args, **kwargs):
        raise AssertionError("an unattended run must not build a model router")

    for module in (settlement_orchestrator, ar_orchestrator, workflow_fusion):
        monkeypatch.setattr(module, "ModelRouter", no_model)
    # The PDF is most of a run's time and none of what is tested here (`pdf` restores it).
    shop_pdf = workflow_chassis.render_workflow_pdf
    monkeypatch.setattr(workflow_chassis, "render_workflow_pdf", lambda *a, **k: None)
    # ctime cannot be set from a test: a file arrives when its mtime says.
    monkeypatch.setattr(fp, "_arrived", lambda st: st.st_mtime)
    return Shop(store, monkeypatch, shop_pdf)


class Shop:
    def __init__(self, store, monkeypatch, pdf):
        self.store, self.monkeypatch, self.pdf = store, monkeypatch, pdf
        self.cid = ms.get_or_create_company(A, company_name="甲公司")
        ms.merge_profile(self.cid, {"company_name": "甲公司"})
        self.account = store.find_by_email(A)["id"]
        fp.save_job(self.cid, enabled=True)
        self.dir = fp.folder(self.cid)

    def drop(self, name, rows, *, ago=3600):
        """Save rows as a CSV that arrived `ago` seconds ago."""
        path = os.path.join(self.dir, name)
        with open(path, "wb") as fh:
            fh.write(rows if isinstance(rows, bytes) else table(rows))
        self.touch(name, ago)
        return path

    def touch(self, name, ago):
        at = datetime.now().timestamp() - ago
        os.utime(os.path.join(self.dir, name), (at, at))

    def check(self, **kw):
        return fp.check(self.cid, self.account, **kw)

    def a_day_passes(self):
        """Everything that has happened so far moves one day into the past."""
        for name in os.listdir(self.dir):
            path = os.path.join(self.dir, name)
            at = os.stat(path).st_mtime - DAY
            os.utime(path, (at, at))
        with db.session_scope() as s:
            for row in s.query(UploadCoverage).all():
                row.created_at -= timedelta(days=1)

    def runs(self):
        """[(run id, the names of its files)] of the pickup's runs, oldest first."""
        return [(r["run_id"], sorted(r["files"])) for r in
                reversed(fp.payload(self.cid)["recent"])]

    def files(self):
        return [files for _, files in self.runs()]

    def waiting(self):
        return [w["text"] for w in fp.payload(self.cid)["waiting"]]

    def problems(self):
        return {p["name"]: p["reason"] for p in fp.payload(self.cid)["problems"]}

    def client(self, email=A):
        client = app.app.test_client()
        with client.session_transaction() as sess:
            sess["customer_id"] = self.store.find_by_email(email)["id"]
        return client


def table(rows):
    out = io.StringIO()
    writer = csv.DictWriter(out, list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue().encode("utf-8")


# ---------------------------------------------------------------------------
# The exports. Each covers the days first..last, counted back from today.
# ---------------------------------------------------------------------------
def span(first, last):
    return range(first, last - 1, -1)


def platform(first, last, shop="A"):
    return [{"交易时间": iso(n), "商户订单号": f"{shop}{iso(n)}", "状态": "SUCCESS",
             "订单金额": f"{100 + n}", "结算金额": f"{100 + n}", "手续费": "0", "退款金额": "0"}
            for n in span(first, last)]


def bank(first, last, skip=(), payer="平台"):
    return [{"交易日期": iso(n), "收入金额": f"{101 + n}", "对方户名": payer}
            for n in span(first, last) if n not in skip]


def ledger(first, last):
    return [{"商户订单号": f"A{iso(n)}", "下单时间": iso(n), "订单金额": f"{100 + n}"}
            for n in span(first, last)]


def amazon(first, last):
    return [{"settlement-id": "S1", "transaction-type": "Order", "order-id": f"Z{iso(n)}",
             "amount-type": "ItemPrice", "amount-description": "Principal", "amount": "10",
             "currency": "USD", "posted-date": iso(n)} for n in span(first, last)]


def unpaid(n=3, start=40):
    return [{"发票号": f"INV{i}", "客户编号": f"C{i}", "客户名称": f"客户{i}", "开票日期": iso(start),
             "到期日": iso(start - 30), "账期天数": "30", "金额": "5000", "币种": "CNY", "备注": ""}
            for i in range(n)]


def received(ago=5, amount="100"):
    return [{"流水号": f"P{ago}", "客户编号": "C9", "收款日期": iso(ago), "收款金额": amount,
             "对应发票号": ""}]


CUSTOMERS = [{"客户编号": "C0", "客户名称": "客户0", "账期天数": "30", "信用额度": "", "联系方式": ""}]


def purchases(first, last, sellers=("供应商1", "供应商2"), buyer="甲公司", **extra):
    return [{"发票号": f"J{iso(n)}", "发票类型": "专票", "购方名称": buyer,
             "销售方": sellers[n % len(sellers)], "价税合计": "11300", "税额": "1300",
             "税率": "13%", "开票日期": iso(n), **extra} for n in span(first, last)]


def papers(first, last, missing=()):
    """The four 三流合一 exports; `missing` orders have no customs declaration."""
    days = span(first, last)
    return {
        "orders": [{"订单号": f"T{iso(n)}", "卖方": "甲公司", "买方": "X", "金额": "100",
                    "币种": "CNY", "数量": "1", "日期": iso(n)} for n in days],
        "customs": [{"报关单号": f"B{iso(n)}", "订单号": f"T{iso(n)}", "经营单位": "甲公司",
                     "成交金额": "100", "数量": "1", "报关日期": iso(n)} for n in days
                    if n not in missing],
        "invoices": [{"发票号": f"F{iso(n)}", "订单号": f"T{iso(n)}", "销售方": "甲公司",
                      "价税合计": "100", "数量": "1", "开票日期": iso(n)} for n in days],
        "receipts": [{"订单号": f"T{iso(n)}", "收款主体": "甲公司", "收款金额": "100",
                      "币种": "CNY", "收款日期": iso(n)} for n in days],
    }


# ---------------------------------------------------------------------------
# Safety
# ---------------------------------------------------------------------------
def test_it_is_off_until_the_seller_turns_it_on(shop):
    assert not os.path.exists(fp.folder(999)) and fp.payload(999)["enabled"] is False
    with db.session_scope() as s:
        s.query(ScheduledJob).delete()
    shop.drop("p.csv", platform(20, 1))
    shop.drop("b.csv", bank(20, 0))
    assert shop.check() is None and shop.runs() == []
    fp.save_job(shop.cid, enabled=True)
    fp.save_job(shop.cid, enabled=False)
    assert shop.check() is None and shop.runs() == []


def test_a_pair_of_files_runs_without_a_model_and_fills_the_page(shop):
    shop.monkeypatch.setattr(workflow_chassis, "render_workflow_pdf", shop.pdf)
    shop.drop("平台.csv", platform(20, 1))
    shop.drop("银行.csv", bank(20, 0, skip=(9,)))     # one payout never arrived
    assert shop.check() == RUN_SUCCEEDED
    (run_id, files), = shop.runs()
    assert files == ["平台.csv", "银行.csv"]
    run = ms.get_run(run_id)
    assert (run["status"], run["kind"], run["total_cost_yuan"]) == (RUN_SUCCEEDED, "recon", 0)
    today = operator_today.build(shop.cid)
    assert [i["amount_now"] for i in today["act_on"]] == [110]
    doc = shop.client().get(f"/api/recon/result/{run_id}").get_json()
    assert "没有调用模型" in doc["final_report"] and "【1】" in doc["final_report"]
    assert doc["review"] == {"outcome": "facts_only", "verification": "not_needed"}
    assert doc["has_pdf"]


def test_receivables_run_without_a_model_and_without_dunning_drafts(shop):
    shop.drop("应收.csv", unpaid())
    shop.drop("回款.csv", received())
    assert shop.check() == RUN_SUCCEEDED
    causes = [i["cause"] for i in operator_items.list_items(shop.cid, source_kind="ar")]
    assert causes.count("逾期应收") == 3
    with db.session_scope() as s:
        assert s.query(DunningMessage).count() == 0
    doc = shop.client().get(f"/api/ar/result/{shop.runs()[0][0]}").get_json()
    assert "没有调用模型" in doc["final_report"]


def test_a_fusion_review_is_not_started_either(shop):
    shop.monkeypatch.setenv("FUSION_WORKFLOWS", "all")
    shop.drop("p.csv", platform(20, 1))
    shop.drop("b.csv", bank(20, 0))
    shop.drop("j.csv", purchases(20, 1))
    assert shop.check() == RUN_SUCCEEDED and len(shop.runs()) == 2
    assert all(ms.get_run(r)["total_cost_yuan"] == 0 for r, _ in shop.runs())


def test_the_sellers_files_are_left_exactly_as_they_are(shop):
    shop.drop("p.csv", platform(20, 1))
    shop.drop("b.csv", bank(20, 0))
    shop.drop("bad.csv", b"\x7fELF not a table")

    def snapshot():
        out = {}
        for name in sorted(os.listdir(shop.dir)):
            path = os.path.join(shop.dir, name)
            with open(path, "rb") as fh:
                out[name] = (fh.read(), os.stat(path).st_mtime_ns, os.stat(path).st_mode)
        return out

    before = snapshot()
    assert shop.check() == RUN_SUCCEEDED
    assert snapshot() == before and len(before) == 3


def test_copies_are_encrypted_when_the_install_encrypts_uploads(shop):
    from cryptography.fernet import Fernet
    shop.monkeypatch.setenv("FERNET_KEYS", Fernet.generate_key().decode())
    shop.drop("p.csv", platform(20, 1))
    shop.drop("b.csv", bank(20, 0))
    assert shop.check() == RUN_SUCCEEDED
    copies = [os.path.join(d, f) for d, _, fs in os.walk(os.environ["UPLOAD_DIR"]) for f in fs]
    assert len(copies) == 2
    for path in copies:
        with open(path, "rb") as fh:
            assert crypto.looks_encrypted(fh.read())
        assert "交易" in crypto.read_plaintext(path).decode("utf-8")


def test_links_subfolders_and_other_files_are_never_opened(shop, tmp_path):
    secret = tmp_path / "secret.csv"
    secret.write_bytes(table(platform(20, 1)))
    link = os.path.join(shop.dir, "link.csv")
    os.symlink(secret, link)
    os.utime(link, (1, 1), follow_symlinks=False)       # not left out for being new
    os.makedirs(os.path.join(shop.dir, "sub.csv"))
    os.makedirs(os.path.join(shop.dir, "old"))
    with open(os.path.join(shop.dir, "old", "p.csv"), "wb") as fh:
        fh.write(table(platform(20, 1)))
    for name in ("~$p.xlsx", ".hidden.csv", "notes.txt", "p.csv.crdownload"):
        shop.drop(name, platform(20, 1))
    opened = []
    real = fp._read
    shop.monkeypatch.setattr(fp, "_read", lambda cid, name: opened.append(name) or real(cid, name))
    assert shop.check() == fp.STATUS_NOTHING
    assert opened == [] and shop.problems() == {} and shop.waiting() == []
    with pytest.raises(OSError):
        real(shop.cid, "link.csv")       # a link swapped in after the listing


def test_each_account_has_its_own_folder_and_results(shop):
    other = ms.get_or_create_company(B, company_name="乙公司")
    fp.save_job(other, enabled=True)
    assert fp.folder(other) != shop.dir
    shop.drop("p.csv", platform(20, 1))
    shop.drop("b.csv", bank(20, 0))
    assert shop.check() == RUN_SUCCEEDED
    assert fp.check(other, "x") == fp.STATUS_NOTHING
    theirs = fp.payload(other)
    assert theirs["recent"] == [] and theirs["waiting"] == [] and theirs["problems"] == []
    # A restored database can give a run id of the saved page text to another account.
    fp._save_state(other, fp._load_state(shop.cid))
    assert len(shop.runs()) == 1 and fp.payload(other)["recent"] == []


def test_the_folder_can_be_moved(shop, tmp_path):
    shop.monkeypatch.setenv("PICKUP_DIR", str(tmp_path / "导出"))
    assert fp.folder(shop.cid) == str(tmp_path / "导出" / str(shop.cid))
    assert shop.check() == fp.STATUS_NOTHING and os.path.isdir(fp.folder(shop.cid))


# ---------------------------------------------------------------------------
# What a file is
# ---------------------------------------------------------------------------
def kinds(shop, rows, name="x.csv", company="甲公司"):
    """{(source, role)} the file is used for, and why not when it is none."""
    data = rows if isinstance(rows, bytes) else table(rows)
    all_units = fp.units(shop.cid)
    got = fp._inspect(data, name, all_units, company)
    return ({(k, m["role"]) for k, m in got["matches"].items()}, got["status"])


def test_every_documented_export_is_recognised(shop):
    p = papers(20, 1)
    exports = [{"报关单号": "B1", "订单号": "O1", "出口额": "100", "退税率": "13%", "报关日期": iso(3)}]
    settled = [{"订单号": "O1", "收汇金额": "100", "已结汇金额": "100", "结汇日期": iso(2)}]
    free = [{"出口单号": "E1", "出口额": "100", "综服平台登记": "是", "出口日期": iso(2)}]
    costs = [{"发票号": "K1", "金额": "100", "开票日期": iso(2)}]
    sold = [{"凭证号": "V1", "销项税额": "13", "金额": "100", "日期": iso(2)}]
    shipped = [{"运单号": "W1", "订单号": "O1", "件数": "1", "发货日期": iso(2)}]
    for rows, want in (
            (platform(5, 1), {("settlement:generic", "platform")}),
            (amazon(5, 1), {("settlement:amazon", "platform")}),
            (bank(5, 1), {("settlement:generic", "bank"), ("settlement:amazon", "bank")}),
            (ledger(5, 1), {("settlement:generic", "ledger")}),
            (unpaid(), {("ar", "invoices")}),
            (received(), {("ar", "payments")}),
            (CUSTOMERS, {("ar", "customers")}),
            (p["orders"], {("threeflow", "orders")}),
            (p["customs"], {("threeflow", "customs")}),
            (p["invoices"], {("threeflow", "invoices")}),
            (p["receipts"], {("threeflow", "receipts")}),
            (shipped, {("threeflow", "logistics")}),
            (exports, {("rebate", "exports")}),
            (settled, {("rebate", "receipts")}),
            (purchases(5, 1), {("invoice", "invoices"), ("rebate", "input_invoices")}),
            (sold, {("invoice", "sales")}),
            (free, {("vatexempt", "exports")}),
            (costs, {("vatexempt", "cost_invoices")})):
        assert kinds(shop, rows) == (want, "ok")


def test_a_column_the_engine_does_not_need_may_be_missing(shop):
    p = papers(5, 1)
    for role, column in (("customs", "报关单号"), ("invoices", "发票号"), ("orders", "币种")):
        rows = [{k: v for k, v in r.items() if k != column} for r in p[role]]
        assert kinds(shop, rows) == ({("threeflow", role)}, "ok")
        for needed in ("订单号", {"customs": "成交金额", "invoices": "价税合计", "orders": "金额"}[role]):
            assert kinds(shop, [{k: v for k, v in r.items() if k != needed}
                                for r in rows])[1] != "ok"


def test_a_purchase_list_is_told_from_a_sales_list(shop):
    both = {("invoice", "invoices"), ("rebate", "input_invoices")}
    one = ("供应商1",)
    assert kinds(shop, purchases(5, 1, sellers=one))[0] == both          # bought by us
    assert kinds(shop, purchases(5, 1, sellers=("甲公司",), buyer="客户")) == (set(), "unclear")
    assert kinds(shop, purchases(5, 1, sellers=one, buyer="乙")) == (set(), "unclear")
    assert kinds(shop, purchases(5, 1, sellers=one, buyer="甲公司"), company="")[1] == "unclear"
    assert kinds(shop, purchases(5, 1), company="")[0] == both           # several suppliers

    def no_buyer(sellers, **extra):
        return [{k: v for k, v in r.items() if k != "购方名称"}
                for r in purchases(5, 1, sellers=sellers, **extra)]

    assert kinds(shop, no_buyer(("供应商1", "供应商2")))[0] == both
    assert kinds(shop, no_buyer(one)) == (set(), "unclear")
    # With export order numbers it may be our own two companies' sales.
    assert kinds(shop, no_buyer(("甲公司", "甲贸易"), 订单号="O1")) == (set(), "unclear")
    assert kinds(shop, no_buyer(("甲公司",), 订单号="O1"))[0] == {("threeflow", "invoices")}
    assert kinds(shop, purchases(5, 1, 订单号="O1"))[0] == both
    # A purchase list with order numbers but no tax is no sales list either.
    no_tax = [{k: v for k, v in r.items() if k != "税额"} for r in purchases(5, 1, 订单号="O1")]
    assert kinds(shop, no_tax) == (set(), "unclear")


def test_a_file_that_cannot_be_used_says_why(shop):
    shop.drop("other.csv", [{"SKU": "1", "库存": "3"}])
    shop.drop("empty.csv", b"\xe4\xba\xa4\xe6\x98\x93\xe6\x97\xb6\xe9\x97\xb4\n")
    shop.drop("broken.xlsx", b"not a workbook")
    shop.drop("program.csv", b"#!/bin/sh\necho hi\n")
    shop.drop("undated.csv", [{**r, "交易日期": "?"} for r in bank(5, 1)])
    shop.drop("both.csv", [{**r, "下单时间": r["交易时间"]} for r in platform(5, 1)])
    shop.drop("which.csv", purchases(5, 1, sellers=("供应商1",), buyer="乙公司"))
    shop.monkeypatch.setattr(fp.config, "MAX_UPLOAD_BYTES_PER_FILE", 4000)
    shop.drop("big.csv", platform(90, 1))
    assert shop.check() == fp.STATUS_NOTHING
    reasons = shop.problems()
    assert set(reasons) == {"other.csv", "empty.csv", "broken.xlsx", "program.csv",
                            "undated.csv", "big.csv", "both.csv", "which.csv"}
    assert {p["name"] for p in fp.payload(shop.cid)["problems"] if p["by_hand"]} == {
        "both.csv", "which.csv"}
    for name, word in (("other.csv", "表头"), ("empty.csv", "没有数据"), ("broken.xlsx", "打不开"),
                       ("program.csv", "可执行"), ("undated.csv", "日期"), ("big.csv", "上限"),
                       ("both.csv", "同时像"), ("which.csv", "看不出")):
        assert word in reasons[name]


def test_an_accounts_own_column_names_are_recognised(shop):
    rows = [{"到账日": r["交易日期"], "收入金额": r["收入金额"]} for r in bank(20, 0)]
    shop.drop("p.csv", platform(20, 1))
    shop.drop("b.csv", rows)
    assert shop.check() == fp.STATUS_NOTHING and "b.csv" in shop.problems()
    ms.merge_profile(shop.cid, {"recon": {"platforms": {"generic": {
        "column_map": {"bank": {"event_time": "到账日"}}}}}})
    assert shop.check() == RUN_SUCCEEDED and shop.problems() == {}


def test_a_file_the_computer_cannot_read_yet_does_not_hold_up_the_others(shop):
    shop.drop("p.csv", platform(20, 1))
    shop.drop("b.csv", bank(20, 0))
    shop.drop("locked.csv", ledger(20, 1))
    real, locked = fp._read, {"locked.csv"}

    def read(cid, name):
        if name in locked:
            raise PermissionError(name)
        return real(cid, name)

    shop.monkeypatch.setattr(fp, "_read", read)
    assert shop.check() == RUN_SUCCEEDED and "读不了" in shop.problems()["locked.csv"]
    locked.clear()
    assert shop.check() == RUN_SUCCEEDED and shop.problems() == {}
    assert shop.files()[-1] == ["b.csv", "locked.csv", "p.csv"]


# ---------------------------------------------------------------------------
# Which files run together
# ---------------------------------------------------------------------------
def test_todays_file_waits_for_todays_other_file(shop):
    shop.drop("p1.csv", platform(30, 2))
    assert shop.check() == fp.STATUS_NOTHING
    assert "p1.csv" in shop.waiting()[0] and "银行流水" in shop.waiting()[0]
    shop.drop("b1.csv", bank(30, 2))
    assert shop.check() == RUN_SUCCEEDED and shop.waiting() == []
    shop.a_day_passes()
    shop.drop("p2.csv", platform(29, 1))
    assert shop.check() == fp.STATUS_NOTHING and "p2.csv" in shop.waiting()[0]
    shop.drop("b2.csv", bank(29, 1))
    assert shop.check() == RUN_SUCCEEDED
    assert shop.files() == [["b1.csv", "p1.csv"], ["b2.csv", "p2.csv"]]


def test_an_unchanged_export_saved_again_counts_as_todays(shop):
    """A weekend: orders came in, but the bank statement is the same file as yesterday."""
    shop.drop("p1.csv", platform(30, 3))
    shop.drop("b.csv", bank(30, 3))
    assert shop.check() == RUN_SUCCEEDED
    shop.a_day_passes()
    shop.a_day_passes()
    shop.drop("p2.csv", platform(29, 1), ago=15 * 3600)
    assert shop.check() == fp.STATUS_NOTHING
    shop.drop("b (1).csv", bank(30, 3), ago=60)
    assert shop.check() == RUN_SUCCEEDED and shop.files()[-1] == ["b (1).csv", "p2.csv"]


def test_a_weekly_bank_file_serves_each_daily_platform_file(shop):
    for n in range(8, 1, -1):
        shop.drop(f"p{n}.csv", platform(n + 2, n), ago=n * DAY)
    assert shop.check() == fp.STATUS_NOTHING
    shop.drop("week.csv", bank(14, 1))
    assert shop.check() == RUN_SUCCEEDED
    assert shop.files() == [[f"p{n}.csv", "week.csv"] for n in range(8, 1, -1)]
    assert shop.check() == fp.STATUS_NOTHING


def test_after_days_away_each_file_goes_with_its_own_day(shop):
    for n in (3, 2, 1):
        shop.drop(f"p{n}.csv", platform(n + 29, n), ago=n * DAY)
        shop.drop(f"b{n}.csv", bank(n + 29, n), ago=n * DAY)
    assert shop.check() == RUN_SUCCEEDED
    assert shop.files() == [[f"b{n}.csv", f"p{n}.csv"] for n in (3, 2, 1)]


def test_a_missed_day_does_not_hold_back_the_next(shop):
    """No bank file on the second day: the third day's serves both platform files."""
    shop.drop("p3.csv", platform(32, 3))
    shop.drop("b3.csv", bank(32, 3))
    assert shop.check() == RUN_SUCCEEDED
    shop.a_day_passes()
    shop.drop("p2.csv", platform(31, 2))
    assert shop.check() == fp.STATUS_NOTHING
    shop.a_day_passes()
    shop.drop("p1.csv", platform(30, 1))
    shop.drop("b1.csv", bank(30, 2))            # nothing arrived on the last day
    assert shop.check() == RUN_SUCCEEDED and shop.waiting() == []
    assert shop.files()[1:] == [["b1.csv", "p2.csv"], ["b1.csv", "p1.csv"]]


def test_a_run_waits_for_a_file_the_last_one_used(shop):
    """Without its ledger, 对账 would close the ledger's problems as solved."""
    shop.drop("p1.csv", platform(30, 2))
    shop.drop("b1.csv", bank(30, 2))
    shop.drop("l1.csv", ledger(30, 2))
    assert shop.check() == RUN_SUCCEEDED and len(shop.files()[0]) == 3
    shop.a_day_passes()
    shop.drop("p2.csv", platform(29, 1))
    shop.drop("b2.csv", bank(29, 1))
    assert shop.check() == fp.STATUS_NOTHING
    assert "账本" in shop.waiting()[0] and "手动核算一次" in shop.waiting()[0]
    shop.drop("l2.csv", ledger(29, 1))
    assert shop.check() == RUN_SUCCEEDED and shop.files()[-1] == ["b2.csv", "l2.csv", "p2.csv"]


def test_threeflow_and_rebate_wait_for_papers_whose_absence_would_look_like_problems(shop):
    p = papers(20, 1)
    for role in ("customs", "invoices", "receipts"):
        shop.drop(f"{role}.csv", p[role])
    assert shop.check() == fp.STATUS_NOTHING
    assert ["订单/合同" in t for t in shop.waiting()] == [True]
    shop.drop("orders.csv", p["orders"])
    assert shop.check() == RUN_SUCCEEDED and shop.waiting() == []
    assert operator_items.list_items(shop.cid) == []
    shop.drop("报关.csv", [{"报关单号": "B1", "订单号": "O1", "出口额": "100", "退税率": "13%",
                         "报关日期": iso(3)}])
    assert shop.check() == fp.STATUS_NOTHING
    assert "进项专票" in shop.waiting()[0] and "收汇" in shop.waiting()[0]
    assert "手动核算" not in shop.waiting()[0]              # by hand it would look like problems too


def test_a_run_by_hand_without_the_ledger_ends_the_wait_for_it(shop):
    shop.drop("p1.csv", platform(30, 2))
    shop.drop("b1.csv", bank(30, 2))
    shop.drop("l1.csv", ledger(30, 2))
    assert shop.check() == RUN_SUCCEEDED
    shop.a_day_passes()
    run = ms.create_run(shop.cid, "by hand", kind="recon")
    result = settlement_orchestrator.settlement_engine.run_settlement(
        {role: (shop.drop(f"../{role}.csv", rows), role) for role, rows in
         (("platform", platform(29, 1)), ("bank", bank(29, 1)))},
        settlement_orchestrator.settlement_templates.load_pack("generic"))
    ms.save_settlement_report(shop.cid, run, result, platform="generic")
    operator_items.save_upload_coverage(shop.cid, run, "settlement", result["coverage"])
    shop.a_day_passes()
    shop.drop("p2.csv", platform(28, 0))
    shop.drop("b2.csv", bank(28, 0))
    assert shop.check() == RUN_SUCCEEDED and shop.files()[-1] == ["b2.csv", "p2.csv"]


def test_files_that_share_no_days_do_not_run_together(shop):
    shop.drop("p.csv", platform(60, 40))
    shop.drop("b.csv", bank(20, 1))
    assert shop.check() == fp.STATUS_NOTHING and shop.runs() == []
    assert "p.csv" in shop.waiting()[0]


def test_only_the_newest_receivables_list_runs(shop):
    shop.drop("old.csv", unpaid(5), ago=3 * DAY)
    shop.drop("new.csv", unpaid(2))
    shop.drop("pay-old.csv", received(9), ago=3 * DAY)
    assert shop.check() == RUN_SUCCEEDED
    shop.drop("pay-new.csv", received(2))       # an hour later, still today's export
    assert shop.check() == RUN_SUCCEEDED
    assert shop.files() == [["new.csv", "pay-old.csv"], ["new.csv", "pay-new.csv"]]
    items = operator_items.list_items(shop.cid, source_kind="ar", states=("open",))
    assert [i["cause"] for i in items].count("逾期应收") == 2
    shop.a_day_passes()
    shop.drop("pay-tomorrow.csv", received(1))
    assert shop.check() == fp.STATUS_NOTHING and "应收发票台账" in shop.waiting()[0]


def ar_items(shop):
    return {i["ref"]: i["state"] for i in operator_items.list_items(shop.cid, source_kind="ar")
            if i["cause"] == "逾期应收"}


def test_a_receivables_list_counts_for_the_day_it_was_saved(shop):
    """After quiet days the newest date inside a list is older than the list itself."""
    shop.drop("inv1.csv", unpaid(2))
    shop.drop("pay1.csv", received(1))
    assert shop.check() == RUN_SUCCEEDED and ar_items(shop) == {"INV0": "open", "INV1": "open"}
    shop.a_day_passes()
    shop.drop("inv2.csv", unpaid(3)[1:])        # INV0 is paid and INV2 is new
    shop.drop("pay2.csv", received(9))
    assert shop.check() == RUN_SUCCEEDED
    assert ar_items(shop) == {"INV0": "closed_by_data", "INV1": "open", "INV2": "open"}


def test_an_unchanged_receivables_list_saved_on_a_later_day_shows_what_fell_due(shop):
    due_today = [{**unpaid(1)[0], "到期日": iso(0)}]
    shop.drop("inv.csv", due_today, ago=120)        # an hour ago is yesterday right after midnight
    shop.drop("pay.csv", received(), ago=120)
    assert shop.check() == RUN_SUCCEEDED and ar_items(shop) == {}
    shop.touch("inv.csv", 60)                                       # saved again the same day
    shop.touch("pay.csv", 60)
    assert shop.check() == fp.STATUS_NOTHING and shop.waiting() == []
    tomorrow = TODAY + timedelta(days=1)
    shop.monkeypatch.setattr(operator_items, "business_today", lambda: tomorrow)
    assert shop.check() == fp.STATUS_NOTHING                        # not saved again: unknown
    shop.touch("inv.csv", -DAY)
    assert shop.check() == fp.STATUS_NOTHING
    shop.touch("pay.csv", -DAY)
    shop.monkeypatch.setattr(fp.time, "time", lambda: datetime.now().timestamp() + DAY + 3600)
    assert shop.check() == RUN_SUCCEEDED and ar_items(shop) == {"INV0": "open"}
    assert shop.check() == fp.STATUS_NOTHING and len(shop.runs()) == 2


def test_the_date_of_a_receivables_list(shop):
    def as_of(saved_on, invoices=(), paid=9):
        result = ar_orchestrator.ar_aging_engine.aging_from_records(
            {"invoices": unpaid(1) + list(invoices), "payments": received(paid)},
            ar_orchestrator.ar_templates.load_pack(None), saved_on=saved_on)
        return result["coverage"]["as_of"]

    day = TODAY
    typo = [{**unpaid(1)[0], "发票号": "X", "开票日期": iso(-300)}]
    assert as_of(None) == iso(9) and as_of(None, typo) == iso(-300)     # as it always was
    assert as_of(day) == iso(0) and as_of(day, typo) == iso(0)
    assert as_of(date(1980, 1, 1)) == iso(9)                    # a tool that stamps every file


def test_a_hand_upload_says_when_its_list_was_saved(shop):
    client, seen = shop.client(), []
    shop.monkeypatch.setattr(app.threading, "Thread", _Now)
    shop.monkeypatch.setattr(app, "_run_ar", lambda **kw: seen.append(kw["saved_on"]))
    for sent in (iso(3), iso(-5), "yesterday", None):
        data = {"invoices_file": (io.BytesIO(table(unpaid())), "i.csv"),
                "payments_file": (io.BytesIO(table(received())), "p.csv")}
        if sent:
            data["invoices_saved_on"] = sent
        assert client.post("/api/ar/run", data=data,
                           content_type="multipart/form-data").status_code == 200
    assert seen == [TODAY - timedelta(days=3), TODAY, None, None]


def test_the_customer_list_is_reused_from_day_to_day(shop):
    shop.drop("客户.csv", CUSTOMERS)
    shop.drop("inv1.csv", unpaid(3))
    shop.drop("pay1.csv", received(5))
    assert shop.check() == RUN_SUCCEEDED
    shop.a_day_passes()
    shop.drop("inv2.csv", unpaid(2))
    shop.drop("pay2.csv", received(1))
    assert shop.check() == RUN_SUCCEEDED
    assert shop.files()[-1] == ["inv2.csv", "pay2.csv", "客户.csv"]


def test_a_corrected_export_of_the_same_days_replaces_the_first(shop):
    shop.drop("p.csv", platform(20, 1))
    shop.drop("b.csv", bank(20, 0, skip=(9,)), ago=7200)
    shop.drop("b (1).csv", bank(20, 0))
    assert shop.check() == RUN_SUCCEEDED
    assert shop.files() == [["b (1).csv", "p.csv"]]
    assert operator_items.list_items(shop.cid) == []


def test_two_shops_in_one_folder_stop_that_workflow(shop):
    shop.drop("美国站.csv", platform(20, 1, shop="US"))
    shop.drop("b.csv", bank(20, 0))
    shop.drop("j.csv", purchases(20, 1))
    assert shop.check() == RUN_SUCCEEDED and len(shop.runs()) == 2
    shop.a_day_passes()
    shop.drop("欧洲站.csv", platform(20, 1, shop="EU"))
    shop.drop("b2.csv", bank(20, 0) + bank(0, 0, payer="x"))
    assert shop.check() == fp.STATUS_NOTHING
    text, = shop.waiting()
    assert "美国站.csv" in text and "欧洲站.csv" in text and "两个店铺" in text
    os.remove(os.path.join(shop.dir, "美国站.csv"))
    assert shop.check() == RUN_SUCCEEDED


def test_the_same_shops_files_of_neighbouring_periods_are_not_two_shops(shop):
    """Settlement periods meet on one day, with different orders on each side of it."""
    shop.drop("p1.csv", platform(28, 14, shop="X"))
    shop.drop("p2.csv", platform(14, 1, shop="Y"))
    shop.drop("b.csv", bank(28, 0))
    assert shop.check() == RUN_SUCCEEDED
    assert shop.files() == [["b.csv", "p1.csv"], ["b.csv", "p2.csv"]]


def test_amazon_and_another_platform_share_one_bank_statement(shop):
    shop.drop("a.csv", amazon(20, 1))
    shop.drop("p.csv", platform(20, 1))
    shop.drop("b.csv", bank(20, 0))
    assert shop.check() == RUN_SUCCEEDED
    assert sorted(shop.files()) == [["a.csv", "b.csv"], ["b.csv", "p.csv"]]
    assert shop.check() == fp.STATUS_NOTHING


def test_a_bank_statement_alone_says_what_is_missing_once(shop):
    shop.drop("b.csv", bank(20, 0))
    assert shop.check() == fp.STATUS_NOTHING
    assert shop.waiting() == ["银行流水「b.csv」还缺同期的平台结算单"]


def test_one_mistyped_future_date_does_not_make_a_file_cover_everything(shop):
    typo = platform(30, 2)
    typo[3]["交易时间"] = "2099-01-01"
    shop.drop("p1.csv", typo, ago=DAY)
    shop.drop("b1.csv", bank(30, 2), ago=DAY)
    assert shop.check() == RUN_SUCCEEDED
    shop.drop("p2.csv", platform(29, 0))
    shop.drop("b2.csv", bank(29, 0))
    assert shop.check() == RUN_SUCCEEDED and shop.files()[-1] == ["b2.csv", "p2.csv"]


def test_a_bank_file_with_a_mistyped_date_does_not_cover_the_days_after_it(shop):
    typo = bank(30, 2)
    typo[3]["交易日期"] = "2099-01-01"
    shop.drop("p1.csv", platform(30, 2))
    shop.drop("b1.csv", typo)
    assert shop.check() == RUN_SUCCEEDED
    for _ in range(3):
        shop.a_day_passes()
    shop.drop("p2.csv", platform(29, 1))
    assert shop.check() == fp.STATUS_NOTHING and "银行流水" in shop.waiting()[0]


# ---------------------------------------------------------------------------
# Never twice, never half
# ---------------------------------------------------------------------------
def test_the_same_files_never_run_twice(shop):
    shop.drop("p.csv", platform(20, 1))
    shop.drop("b.csv", bank(20, 0))
    assert shop.check() == RUN_SUCCEEDED
    assert shop.check() == fp.STATUS_NOTHING
    os.remove(fp._state_path(shop.cid))                     # only a cache
    shop.drop("p copy.csv", platform(20, 1), ago=0)
    shop.touch("p copy.csv", 60)
    assert shop.check() == fp.STATUS_NOTHING
    with db.session_scope() as s:
        assert s.query(Run).count() == 1


def test_a_second_copy_of_a_used_file_is_not_said_to_be_waiting(shop):
    for name in ("", " copy"):
        shop.drop(f"p{name}.csv", platform(20, 1))
        shop.drop(f"b{name}.csv", bank(20, 0))
        shop.check()
    assert len(shop.runs()) == 1 and shop.waiting() == [] and shop.problems() == {}


def test_files_already_uploaded_by_hand_are_not_run_again(shop):
    client = shop.client()
    shop.monkeypatch.setattr(app.threading, "Thread", _Now)
    shop.monkeypatch.setattr(app, "_run_recon", lambda memory, files_by_role, **kw:
                             settlement_orchestrator.SettlementOrchestrator(
                                 memory, files_by_role, facts_only=True, **kw).run())
    data = {"platform_key": "generic",
            "platform_file": (io.BytesIO(table(platform(20, 1))), "p.csv"),
            "bank_file": (io.BytesIO(table(bank(20, 0))), "b.csv")}
    assert client.post("/api/recon/run", data=data,
                       content_type="multipart/form-data").status_code == 200
    shop.drop("p.csv", platform(20, 1))
    shop.drop("b.csv", bank(20, 0))
    assert shop.check() == fp.STATUS_NOTHING and shop.waiting() == []


def test_a_failed_combination_is_not_retried_until_a_file_changes(shop):
    calls = []

    def broken(*args, **kwargs):
        calls.append(1)
        raise RuntimeError("boom")

    real = fp.settlement_engine.run_settlement
    shop.monkeypatch.setattr(settlement_orchestrator.settlement_engine, "run_settlement", broken)
    shop.drop("p.csv", platform(20, 1))
    shop.drop("b.csv", bank(20, 0))
    assert shop.check() == RUN_FAILED and shop.check() == fp.STATUS_NOTHING
    assert len(calls) == 1
    recent, = fp.payload(shop.cid)["recent"]
    assert recent["status"] == RUN_FAILED and "boom" in recent["error"]
    shop.monkeypatch.setattr(settlement_orchestrator.settlement_engine, "run_settlement", real)
    shop.drop("b.csv", bank(19, 0))
    assert shop.check() == RUN_SUCCEEDED


def test_one_failing_workflow_does_not_stop_the_others(shop):
    shop.monkeypatch.setattr(settlement_orchestrator.settlement_engine, "run_settlement",
                             lambda *a, **k: 1 / 0)
    shop.drop("p.csv", platform(20, 1))
    shop.drop("b.csv", bank(20, 0))
    shop.drop("j.csv", purchases(20, 1))
    assert shop.check() == RUN_FAILED
    assert {r["source"]: r["status"] for r in fp.payload(shop.cid)["recent"]} == {
        "settlement": RUN_FAILED, "invoice": RUN_SUCCEEDED}


def test_nothing_runs_while_a_file_is_still_being_written(shop):
    shop.drop("p.csv", platform(20, 1))
    shop.drop("b.csv", bank(20, 0), ago=2)
    assert shop.check() == fp.STATUS_NOTHING
    assert fp.payload(shop.cid)["settling"] == ["b.csv"] and shop.runs() == []
    slept = []

    def sleep(seconds):         # the button waits; here the file simply grows older
        slept.append(seconds)
        shop.touch("b.csv", fp.SETTLE_SECONDS + 1)

    shop.monkeypatch.setattr(fp.time, "sleep", sleep)
    assert shop.check(patient=True) == RUN_SUCCEEDED and slept == [1]


def test_a_file_replaced_during_a_check_is_left_to_the_next(shop):
    shop.drop("p.csv", platform(20, 1))
    shop.drop("b.csv", bank(20, 0))
    real, reads = fp._read, []

    def read(cid, name):
        reads.append(name)
        if len(reads) == 3:             # both looked at; now the run reads them again
            shop.drop("b.csv", bank(19, 0))
            shop.drop("p.csv", platform(19, 1))
        return real(cid, name)

    shop.monkeypatch.setattr(fp, "_read", read)
    assert shop.check() == fp.STATUS_NOTHING and shop.runs() == []
    assert shop.check() == RUN_SUCCEEDED


def test_only_one_check_at_a_time(shop):
    shop.drop("p.csv", platform(20, 1))
    shop.drop("b.csv", bank(20, 0))
    job = fp.get_job(shop.cid)
    assert fp._claim(job["id"]) and not fp._claim(job["id"])
    assert fp.payload(shop.cid)["checking"] and shop.check() is None and shop.runs() == []
    with db.session_scope() as s:       # that check died with its process
        s.get(ScheduledJob, job["id"]).last_run_at -= fp._LEASE + timedelta(minutes=1)
    assert not fp.payload(shop.cid)["checking"]
    assert shop.check() == RUN_SUCCEEDED and not fp.payload(shop.cid)["checking"]


def test_a_run_cut_short_is_tried_once_more_and_then_left(shop):
    shop.drop("p.csv", platform(20, 1))
    shop.drop("b.csv", bank(20, 0))
    started = []

    class Killed(BaseException):
        pass

    def die(*args, **kwargs):
        started.append(1)
        raise Killed()

    shop.monkeypatch.setattr(settlement_orchestrator.settlement_engine, "run_settlement", die)
    for _ in range(2):
        with pytest.raises(Killed):
            shop.check()
    assert shop.check() == fp.STATUS_NOTHING and len(started) == 2
    with db.session_scope() as s:
        assert [r.status for r in s.query(Run).all()] == [RUN_FAILED] * 2
        assert s.query(Run).filter_by(status=RUN_RUNNING).count() == 0


def test_turning_it_off_stops_the_check_that_is_running(shop):
    shop.drop("p.csv", platform(20, 1))
    shop.drop("b.csv", bank(20, 0))
    shop.drop("j.csv", purchases(20, 1))
    real = fp._run

    def run(*args):
        fp.save_job(shop.cid, enabled=False)
        return real(*args)

    shop.monkeypatch.setattr(fp, "_run", run)
    shop.check()
    assert len(shop.runs()) == 1


# ---------------------------------------------------------------------------
# The setting, the routes and the job
# ---------------------------------------------------------------------------
class _Now:
    """threading.Thread that runs its target at start()."""

    def __init__(self, target, args=(), kwargs=None, daemon=None):
        self._go = lambda: target(*args, **(kwargs or {}))

    def start(self):
        self._go()


def test_the_setting_route_checks_its_input_and_keeps_one_job(shop):
    assert app.app.test_client().get("/api/today/pickup").status_code == 401
    assert app.app.test_client().post("/api/today/pickup/check").status_code == 401
    client = shop.client()
    assert client.post("/api/today/pickup", json={"enabled": "yes"}).status_code == 400
    assert client.post("/api/today/pickup", json={"enabled": False}).get_json()["enabled"] is False
    assert client.post("/api/today/pickup/check").status_code == 400
    body = client.post("/api/today/pickup", json={"enabled": True}).get_json()
    assert body["enabled"] and body["folder"] == shop.dir and body["every_minutes"] == 5
    jobs = [j for j in ms.list_scheduled_jobs(shop.cid) if j["engine_kind"] == fp.JOB_KIND]
    assert [(j["cron_expr"], j["active"]) for j in jobs] == [("*/5 * * * *", True)]


def test_check_now_runs_and_the_page_links_to_the_report(shop):
    shop.monkeypatch.setattr(app.threading, "Thread", _Now)
    shop.drop("p.csv", platform(20, 1))
    shop.drop("b.csv", bank(20, 0))
    client = shop.client()
    assert client.post("/api/today/pickup/check").get_json()["checking"] is True
    body = client.get("/api/today/pickup").get_json()
    assert not body["checking"] and body["checked_at"]
    recent, = body["recent"]
    assert recent["label"] == "对账" and recent["link"] == f"/cross-border/recon/{recent['run_id']}"
    assert shop.dir not in str(body["recent"]) + str(body["problems"])


def test_the_scheduled_job_fires_the_check_and_survives_an_edit(shop):
    shop.drop("p.csv", platform(20, 1))
    shop.drop("b.csv", bank(20, 0))
    job = ms.get_scheduled_job(fp.get_job(shop.cid)["id"])
    out = app._execute_scheduled_job(job)
    assert (out["ran"], out["status"]) == (True, RUN_SUCCEEDED)
    assert fp.get_job(shop.cid)["last_status"] == RUN_SUCCEEDED
    assert ms.list_deliveries(job_id=job["id"]) == []
    client = shop.client()
    listed = client.get("/api/scheduled-jobs").get_json()["jobs"][0]
    client.post("/api/scheduled-jobs/update", json={**listed, "active": False})
    assert fp.get_job(shop.cid)["active"] is False
    client.post("/api/scheduled-jobs/delete", json={"id": job["id"]})
    assert fp.get_job(shop.cid) is None and os.path.isdir(shop.dir)
    assert os.path.exists(os.path.join(shop.dir, "p.csv"))


def test_a_failing_check_is_recorded_and_does_not_raise(shop):
    shop.monkeypatch.setattr(fp, "units", lambda cid: 1 / 0)
    out = app._execute_scheduled_job(ms.get_scheduled_job(fp.get_job(shop.cid)["id"]))
    assert out["status"] == RUN_FAILED and fp.get_job(shop.cid)["last_status"] == RUN_FAILED


def test_a_folder_that_cannot_be_opened_is_said_on_the_page(shop, tmp_path):
    blocker = tmp_path / "blocked"
    blocker.write_text("a file, not a folder")
    shop.monkeypatch.setenv("PICKUP_DIR", str(blocker))
    assert shop.check() == RUN_FAILED and "打不开" in fp.payload(shop.cid)["folder_error"]
    assert shop.client().post("/api/today/pickup", json={"enabled": True}).status_code == 500


def test_signing_in_opens_the_chat():
    with open(os.path.join(ROOT, "frontend/js/main.js"), encoding="utf-8") as fh:
        source = fh.read()
    assert 'const HOME = "/chat";' in source
    assert 'if (path === "/" && state.account) {' in source
    with open(os.path.join(ROOT, "frontend/js/views/landing.js"), encoding="utf-8") as fh:
        assert 'href="/chat" data-nav>开始使用' in fh.read()
