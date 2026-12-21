"""
test_operator_items.py — daily operator, step 2: lasting items.

  - identity keys, the run's window and the ingest rules, one unit at a time;
  - every state change: new, seen, amount changed, reopened, closed by data, out of
    window, held (mass closure, cut-off file), released, snoozed and woken, decided;
  - the safeguards: a file uploaded twice, an older file uploaded late, a re-ingest,
    weak items, company isolation;
  - ranking (tier, money, age) and that nothing is ever totalled across sources;
  - a 30-day simulated month: daily rolling exports for 对账, 应收 and 三流合一 run
    through the real engines, worklist saves and ingest, with planted problems
    (design doc, "Tests"): no duplicates, nothing missed, nothing closed by mistake.

Hermetic: generated files, no network, no model calls.

    .venv/bin/python -m pytest tests/test_operator_items.py -v
"""
import csv
import os
import sys
from datetime import date, datetime, timedelta

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from agent_team import ar_aging_engine, ar_templates  # noqa: E402
from agent_team import (db, metrics_store, operator_items, settlement_engine,  # noqa: E402
                        settlement_templates, threeflow_engine, workflow_chassis)
from agent_team.models import (RUN_KIND_RECON, OperatorItem,  # noqa: E402
                               OperatorItemEvent)

RECON_PACK = settlement_templates.load_pack("generic")
AR_PACK = ar_templates.load_pack("通用")
D0 = date(2026, 6, 1)           # day 1 of the simulated month


def day(n):
    """Day n of the month (day 1 = D0; day 0 and below are the days before)."""
    return D0 + timedelta(days=n - 1)


@pytest.fixture
def fresh_db(tmp_path):
    db.init_db(str(tmp_path / "brain.db"))
    yield


def _company(email="boss@corp.com"):
    return metrics_store.get_or_create_company(email, company_name="Acme")


def _run(cid, label="run"):
    return metrics_store.create_run(cid, label, kind=RUN_KIND_RECON)


def _events(cid, run_id=None, item_id=None):
    with db.session_scope() as s:
        q = s.query(OperatorItemEvent).filter_by(company_id=cid)
        if run_id is not None:
            q = q.filter_by(run_id=run_id)
        if item_id is not None:
            q = q.filter_by(item_id=item_id)
        return [(e.kind, e.run_id, e.actor) for e in q.order_by(OperatorItemEvent.id).all()]


def _by_ref(cid, source=None):
    return {it["ref"] or it["item_key"]: it
            for it in operator_items.list_items(cid, source_kind=source)}


# ---------------------------------------------------------------------------
# Small results built by hand (the unit tests)
# ---------------------------------------------------------------------------
def _range_cov(start, end, rows=10, digest=None):
    return {"kind": "range", "as_of": None, "files": [
        {"role": "orders", "file": "o.csv", "date_from": start.isoformat(),
         "date_to": end.isoformat(), "row_count": rows, "dated_rows": rows,
         "digest": digest}]}


def _cb(refs, start, end, *, rows=10, digest=None, cause="缺流", amount=100):
    """A 三流合一-shaped result: one exception per (ref, event date)."""
    return {"exceptions": [{"ref": r, "cause": cause, "severity": "高", "amount": amount,
                            "event_date": d.isoformat()} for r, d in refs],
            "coverage": _range_cov(start, end, rows, digest)}


def _ar(invoices, as_of, *, rows=None, digest=None):
    """An 应收-shaped result: invoices = [(invoice, customer, amount, due date)]."""
    return {"exceptions": [{"layer": "AR", "cause": "逾期", "grade": "确定", "amount": a,
                            "customer_ref": c, "invoice_ref": i,
                            "event_date": due.isoformat()} for i, c, a, due in invoices],
            "summary": {"as_of": as_of.isoformat()},
            "coverage": {"kind": "complete", "as_of": as_of.isoformat(), "files": [
                {"role": "invoices", "file": "inv.csv", "date_from": "2026-01-01",
                 "date_to": as_of.isoformat(), "row_count": rows or max(len(invoices), 1),
                 "dated_rows": rows or len(invoices), "digest": digest}]}}


def _ingest(cid, source, result, **kw):
    return operator_items.ingest_run(cid, _run(cid), source, result, **kw)


# ---------------------------------------------------------------------------
# 1. Identity keys and the window
# ---------------------------------------------------------------------------
def test_settlement_keys_use_platform_layer_bucket_and_first_ref_not_cause():
    e = {"layer": "L1", "bucket": "部分匹配", "cause": "未解释", "platform_ref": "",
         "bank_ref": "B9", "ledger_ref": "M1"}
    key, strength, ref = operator_items.item_identity("settlement", e, scope="wechat")
    assert (key, strength, ref) == ("wechat|L1|部分匹配|B9", "strong", "B9")
    relabelled = dict(e, cause="退款")       # a better attribution: same problem, same key
    assert operator_items.item_identity("settlement", relabelled, scope="wechat")[0] == key
    weak = operator_items.item_identity("settlement", {"layer": "L3", "cause": "未解释"},
                                        scope="wechat")
    assert weak == ("wechat|weak|未解释", "weak", "")


def test_ar_crossborder_and_cash_keys():
    ident = operator_items.item_identity
    assert ident("ar", {"customer_ref": "C1", "invoice_ref": "I1", "cause": "逾期"}) == \
        ("inv|C1|I1", "strong", "I1")
    assert ident("ar", {"customer_ref": "C1", "invoice_ref": "", "cause": "未匹配收款"}) == \
        ("cust|C1|未匹配收款", "strong", "C1")
    assert ident("ar", {"cause": "未匹配收款"})[1] == "weak"
    # one order can carry several problems: the cause is part of the key
    assert ident("threeflow", {"ref": "O1", "cause": "缺流"})[0] != \
        ident("threeflow", {"ref": "O1", "cause": "金额不一致"})[0]
    assert ident("rebate", {"ref": "", "cause": "汇总"}) == ("weak|汇总", "weak", "")
    assert ident("cash", {})[0] == "crunch"
    with pytest.raises(ValueError):
        ident("payroll", {})


def test_refs_with_the_separator_cannot_collide():
    a = operator_items.item_identity("threeflow", {"ref": "A|B", "cause": "C"})[0]
    b = operator_items.item_identity("threeflow", {"ref": "A", "cause": "B|C"})[0]
    assert a != b


def test_window_is_the_narrowest_range_every_dated_file_reaches():
    cov = {"kind": "range", "files": [
        {"role": "platform", "date_from": "2026-05-01", "date_to": "2026-05-31"},
        {"role": "bank", "date_from": "2026-05-03", "date_to": "2026-06-02"},
        {"role": "ledger", "date_from": None, "date_to": None}]}
    assert operator_items.run_window("settlement", cov) == \
        ("range", date(2026, 5, 3), date(2026, 5, 31))
    apart = {"files": [{"date_from": "2026-01-01", "date_to": "2026-01-31"},
                       {"date_from": "2026-03-01", "date_to": "2026-03-31"}]}
    assert operator_items.run_window("threeflow", apart) == ("range", None, None)
    assert operator_items.run_window("threeflow", {"files": []}) == ("range", None, None)
    assert operator_items.run_window("ar", {"kind": "complete", "as_of": "2026-06-30"}) == \
        ("complete", None, date(2026, 6, 30))


# ---------------------------------------------------------------------------
# 2. Lifecycle
# ---------------------------------------------------------------------------
def test_new_seen_and_amount_changed_keep_one_item(fresh_db):
    cid = _company()
    r1 = _ingest(cid, "threeflow", _cb([("O1", day(5))], day(1), day(10)))
    assert (r1["status"], r1["new"]) == ("ingested", 1)
    r2 = _ingest(cid, "threeflow", _cb([("O1", day(5))], day(2), day(11)))
    assert r2["seen"] == 1
    r3 = _ingest(cid, "threeflow", _cb([("O1", day(5))], day(3), day(12), amount=250))
    assert r3["changed"] == 1
    items = operator_items.list_items(cid)
    assert len(items) == 1
    it = items[0]
    assert (it["amount_first"], it["amount_now"], it["last_covered_to"]) == \
        (100.0, 250.0, day(12).isoformat())
    kinds = [e["kind"] for e in operator_items.item_history(cid, it["id"])]
    assert kinds == ["new", "seen", "amount_changed"]


def test_an_item_closes_when_a_covering_file_no_longer_has_it(fresh_db):
    cid = _company()
    _ingest(cid, "threeflow", _cb([("O1", day(5)), ("O2", day(6))], day(1), day(10)))
    run = _run(cid)
    out = operator_items.ingest_run(cid, run, "threeflow",
                                    _cb([("O2", day(6))], day(2), day(11)))
    assert out["closed"] == 1
    o1 = _by_ref(cid)["O1"]
    assert o1["state"] == "closed_by_data" and o1["closed_at"]
    closed = operator_items.item_history(cid, o1["id"])[-1]
    assert (closed["kind"], closed["run_id"]) == ("closed_by_data", run)   # names the upload


def test_an_item_dated_before_the_window_goes_out_of_window_not_closed(fresh_db):
    cid = _company()
    _ingest(cid, "threeflow", _cb([("OLD", day(2))], day(1), day(10)))
    out = _ingest(cid, "threeflow", _cb([], day(5), day(14)))
    assert (out["out_of_window"], out["closed"]) == (1, 0)
    assert _by_ref(cid)["OLD"]["state"] == "out_of_window"
    # it stays out of window on later runs, and comes back if it appears again
    _ingest(cid, "threeflow", _cb([], day(6), day(15)))
    assert _by_ref(cid)["OLD"]["state"] == "out_of_window"
    _ingest(cid, "threeflow", _cb([("OLD", day(2))], day(1), day(16)))
    assert _by_ref(cid)["OLD"]["state"] == "open"


def test_a_closed_item_that_returns_is_reopened_with_both_events(fresh_db):
    cid = _company()
    _ingest(cid, "threeflow", _cb([("O1", day(5))], day(1), day(10)))
    _ingest(cid, "threeflow", _cb([], day(2), day(11)))
    _ingest(cid, "threeflow", _cb([("O1", day(5))], day(3), day(12)))
    it = _by_ref(cid)["O1"]
    assert it["state"] == "open" and it["closed_at"] is None
    assert [e["kind"] for e in operator_items.item_history(cid, it["id"])] == \
        ["new", "closed_by_data", "reopened"]


def test_problems_dated_outside_the_window_are_not_created_yet(fresh_db):
    cid = _company()
    # a ledger a day ahead of the platform: the newest order looks unmatched
    out = _ingest(cid, "threeflow", _cb([("NEW", day(11)), ("IN", day(5))], day(1), day(10)))
    assert (out["new"], out["unproven"]) == (1, 1)
    assert set(_by_ref(cid)) == {"IN"}
    # once the window reaches its date and it is still there, it is created
    _ingest(cid, "threeflow", _cb([("NEW", day(11)), ("IN", day(5))], day(2), day(11)))
    assert set(_by_ref(cid)) == {"IN", "NEW"}


def test_undated_items_never_close_by_a_range_file(fresh_db):
    cid = _company()
    res = {"exceptions": [{"ref": "O1", "cause": "缺流", "amount": 5, "event_date": None}],
           "coverage": _range_cov(day(1), day(10))}
    _ingest(cid, "threeflow", res)
    _ingest(cid, "threeflow", _cb([], day(1), day(20)))
    assert _by_ref(cid)["O1"]["state"] == "open"


def test_weak_items_are_one_aggregate_per_cause_and_never_close_one_by_one(fresh_db):
    cid = _company()

    def run(amounts, start, end):
        return {"exceptions": [{"ref": "", "cause": "未登记", "amount": a,
                                "event_date": start.isoformat()} for a in amounts],
                "coverage": _range_cov(start, end)}

    _ingest(cid, "vatexempt", run([300, 500, 700], day(1), day(10)))
    items = operator_items.list_items(cid)
    assert len(items) == 1 and items[0]["key_strength"] == "weak"
    assert items[0]["amount_now"] == 1500.0 and items[0]["event_date"] is None
    _ingest(cid, "vatexempt", run([300, 700], day(2), day(11)))     # one of three fixed
    it = operator_items.list_items(cid)[0]
    assert (it["state"], it["amount_now"]) == ("open", 1000.0)
    _ingest(cid, "vatexempt", run([], day(3), day(12)))             # none of that cause
    assert operator_items.list_items(cid)[0]["state"] == "closed_by_data"


def test_ar_is_a_complete_list_so_old_invoices_close_whatever_their_date(fresh_db):
    cid = _company()
    old_due = date(2025, 1, 31)                    # far outside any rolling window
    _ingest(cid, "ar", _ar([("I1", "C1", 7000, old_due), ("I2", "C2", 900, day(3))], day(10)))
    run = _run(cid)
    out = operator_items.ingest_run(cid, run, "ar",
                                    _ar([("I2", "C2", 900, day(3))], day(12)))
    assert (out["closed"], out["out_of_window"]) == (1, 0)
    i1 = _by_ref(cid)["I1"]
    assert i1["state"] == "closed_by_data"
    assert operator_items.item_history(cid, i1["id"])[-1]["run_id"] == run
    # an older 应收 file (as of an earlier date) does not reopen it
    out = _ingest(cid, "ar", _ar([("I1", "C1", 7000, old_due), ("I2", "C2", 900, day(3))],
                                 day(11)))
    assert (out["reopened"], out["older"]) == (0, 2)
    assert _by_ref(cid)["I1"]["state"] == "closed_by_data"


def test_a_decided_item_reopens_only_when_its_amount_grows(fresh_db):
    cid = _company()
    _ingest(cid, "ar", _ar([("I1", "C1", 1000, day(1))], day(5)))
    item_id = _by_ref(cid)["I1"]["id"]
    assert operator_items.decide(cid, item_id, "disputed")["state"] == "decided"
    _ingest(cid, "ar", _ar([("I1", "C1", 1000, day(1))], day(6)))
    assert _by_ref(cid)["I1"]["state"] == "decided"
    _ingest(cid, "ar", _ar([("I1", "C1", 900, day(1))], day(7)))   # partly paid
    assert _by_ref(cid)["I1"]["state"] == "decided"
    _ingest(cid, "ar", _ar([("I1", "C1", 1500, day(1))], day(8)))
    it = _by_ref(cid)["I1"]
    assert it["state"] == "open" and it["decision"] == "disputed"
    # a decided item can still close by data
    operator_items.decide(cid, item_id, "paid")
    _ingest(cid, "ar", _ar([], day(9), rows=1))
    assert _by_ref(cid)["I1"]["state"] == "closed_by_data"


def test_snooze_wakes_on_its_date_on_growth_and_near_a_deadline(fresh_db):
    cid = _company()
    _ingest(cid, "ar", _ar([("I1", "C1", 1000, day(1))], day(1)))
    item_id = _by_ref(cid)["I1"]["id"]
    with pytest.raises(ValueError):
        operator_items.snooze(cid, item_id, 0, today=day(1))
    assert operator_items.snooze(cid, item_id, 3, today=day(1))["snooze_until"] == \
        day(4).isoformat()
    assert operator_items.wake_due(cid, today=day(3)) == 0
    assert operator_items.wake_due(cid, today=day(4)) == 1
    assert _by_ref(cid)["I1"]["state"] == "open"

    # growth of 10% or less keeps it asleep; more wakes it on that run
    operator_items.snooze(cid, item_id, 7, today=day(4))
    _ingest(cid, "ar", _ar([("I1", "C1", 1100, day(1))], day(5)))
    assert _by_ref(cid)["I1"]["state"] == "snoozed"
    _ingest(cid, "ar", _ar([("I1", "C1", 1150, day(1))], day(6)))
    assert _by_ref(cid)["I1"]["state"] == "open"
    assert operator_items.item_history(cid, item_id)[-1]["kind"] == "woke"

    # a deadline coming within 7 days wakes it (a past one does not)
    cash = {"crunch": {"week": 3, "date": day(20).isoformat(), "shortfall": 8000},
            "summary": {"as_of": day(1).isoformat()}}
    _ingest(cid, "cash", cash)
    crunch = _by_ref(cid, "cash")["crunch"]
    operator_items.snooze(cid, crunch["id"], 30, today=day(1))
    assert operator_items.wake_due(cid, today=day(12)) == 0
    assert operator_items.wake_due(cid, today=day(13)) == 1


def test_mass_closure_is_held_as_one_batch_then_confirmed_or_rejected(fresh_db):
    cid = _company()
    invoices = [(f"I{i}", "C1", 1000 + i, day(1)) for i in range(10)]
    _ingest(cid, "ar", _ar(invoices, day(5)))
    short = _run(cid)       # a short 应收 file would otherwise close 8 of 10 invoices
    out = operator_items.ingest_run(cid, short, "ar", _ar(invoices[:2], day(6)))
    assert (out["held"], out["closed"]) == (8, 0)
    held = operator_items.list_items(cid, states=["held"])
    assert len(held) == 8 and {it["held_by_run_id"] for it in held} == {short}
    assert "暂缓关闭" in operator_items.describe(out)

    assert operator_items.reject_held(cid, short) == 8
    assert not operator_items.list_items(cid, states=["held"])
    assert len(operator_items.list_items(cid, states=["open"])) == 10

    again = _run(cid)
    operator_items.ingest_run(cid, again, "ar", _ar(invoices[:2], day(7)))
    assert operator_items.confirm_held(cid, again) == 8
    closed = operator_items.list_items(cid, states=["closed_by_data"])
    assert len(closed) == 8
    assert _events(cid, item_id=closed[0]["id"])[-1] == ("closed_by_data", again, "user")


def test_four_closures_are_not_held(fresh_db):
    cid = _company()
    _ingest(cid, "ar", _ar([(f"I{i}", "C1", 100, day(1)) for i in range(4)], day(5)))
    assert _ingest(cid, "ar", _ar([], day(6), rows=1))["closed"] == 4


def test_a_held_item_seen_again_returns_to_its_previous_state(fresh_db):
    cid = _company()
    invoices = [(f"I{i}", "C1", 100, day(1)) for i in range(6)]
    _ingest(cid, "ar", _ar(invoices, day(5)))
    operator_items.decide(cid, _by_ref(cid)["I0"]["id"], "disputed")
    _ingest(cid, "ar", _ar([], day(6), rows=1))
    assert len(operator_items.list_items(cid, states=["held"])) == 6
    _ingest(cid, "ar", _ar(invoices, day(7)))
    states = {k: v["state"] for k, v in _by_ref(cid).items()}
    assert states.pop("I0") == "decided" and set(states.values()) == {"open"}


def test_undo_close_reopens_in_one_click(fresh_db):
    cid = _company()
    _ingest(cid, "ar", _ar([("I1", "C1", 100, day(1))], day(5)))
    _ingest(cid, "ar", _ar([], day(6), rows=1))
    item_id = _by_ref(cid)["I1"]["id"]
    assert operator_items.undo_close(cid, item_id)["state"] == "open"
    assert _events(cid, item_id=item_id)[-1] == ("reopened", None, "user")
    assert operator_items.undo_close(cid, item_id) is None       # not closed any more


# ---------------------------------------------------------------------------
# 3. Safeguards
# ---------------------------------------------------------------------------
def test_the_same_file_twice_changes_nothing(fresh_db):
    cid = _company()
    first = _run(cid)
    res = _cb([("O1", day(5))], day(1), day(10), digest="b" * 64)
    operator_items.save_upload_coverage(cid, first, "threeflow", res["coverage"])
    operator_items.ingest_run(cid, first, "threeflow", res)
    second = _run(cid)
    operator_items.save_upload_coverage(cid, second, "threeflow", res["coverage"])
    out = operator_items.ingest_run(cid, second, "threeflow", res)
    assert (out["status"], out["same_as_run"]) == ("same_file", first)
    assert "完全相同" in operator_items.describe(out)
    assert _events(cid, run_id=second) == []
    # one changed file is a new upload, not the same one
    third = _run(cid)
    changed = _cb([("O1", day(5))], day(1), day(11), digest="c" * 64)
    operator_items.save_upload_coverage(cid, third, "threeflow", changed["coverage"])
    assert operator_items.ingest_run(cid, third, "threeflow", changed)["status"] == "ingested"


def test_ingesting_a_run_twice_changes_nothing(fresh_db):
    cid = _company()
    _ingest(cid, "threeflow", _cb([("O1", day(5)), ("O2", day(6))], day(1), day(10)))
    run = _run(cid)
    res = _cb([("O2", day(6)), ("O3", day(7))], day(2), day(11))
    first = operator_items.ingest_run(cid, run, "threeflow", res)
    before = (operator_items.list_items(cid), _events(cid))
    second = operator_items.ingest_run(cid, run, "threeflow", res)
    assert (first["status"], second["status"]) == ("ingested", "already_ingested")
    assert (operator_items.list_items(cid), _events(cid)) == before


def test_an_older_file_uploaded_late_closes_and_updates_nothing_newer(fresh_db):
    cid = _company()
    _ingest(cid, "threeflow", _cb([("O1", day(5)), ("O2", day(6))], day(1), day(20)))
    late = _ingest(cid, "threeflow", _cb([("O2", day(6))], day(1), day(10), amount=999))
    assert (late["closed"], late["changed"], late["older"]) == (0, 0, 1)
    items = _by_ref(cid)
    assert items["O1"]["state"] == "open" and items["O2"]["amount_now"] == 100.0


def test_a_cut_off_file_holds_its_closures_and_creates_nothing(fresh_db):
    cid = _company()
    a = _run(cid)
    full = _cb([("O1", day(5)), ("O2", day(6))], day(1), day(10), rows=100)
    operator_items.save_upload_coverage(cid, a, "threeflow", full["coverage"])
    operator_items.ingest_run(cid, a, "threeflow", full)
    b = _run(cid)
    cut = _cb([("O2", day(6)), ("O9", day(7))], day(1), day(10), rows=20)
    operator_items.save_upload_coverage(cid, b, "threeflow", cut["coverage"])
    out = operator_items.ingest_run(cid, b, "threeflow", cut)
    assert out["flags"] == [{"role": "orders", "rows": 20, "previous_rows": 100,
                             "previous_run": a}]
    assert (out["held"], out["closed"], out["new"], out["unproven"]) == (1, 0, 0, 1)
    assert _by_ref(cid)["O1"]["state"] == "held" and "O9" not in _by_ref(cid)


def test_a_cut_off_check_ignores_files_of_other_dates(fresh_db):
    cid = _company()
    a = _run(cid)
    jan = _cb([("O1", date(2026, 1, 5))], date(2026, 1, 1), date(2026, 1, 31), rows=100)
    operator_items.save_upload_coverage(cid, a, "threeflow", jan["coverage"])
    operator_items.ingest_run(cid, a, "threeflow", jan)
    b = _run(cid)
    jun = _cb([], day(1), day(10), rows=20)
    operator_items.save_upload_coverage(cid, b, "threeflow", jun["coverage"])
    assert operator_items.ingest_run(cid, b, "threeflow", jun)["flags"] == []


def test_settlement_items_of_one_platform_are_untouched_by_another(fresh_db):
    cid = _company()

    def recon(platform, refs, start, end):
        return {"summary": {"platform": platform},
                "exceptions": [{"layer": "L1", "bucket": "单边挂账(对方)", "cause": "未解释",
                                "amount": 50, "platform_ref": r, "event_date": d.isoformat()}
                               for r, d in refs],
                "coverage": _range_cov(start, end)}

    _ingest(cid, "settlement", recon("wechat", [("W1", day(3))], day(1), day(10)))
    _ingest(cid, "settlement", recon("alipay", [], day(1), day(10)))
    assert _by_ref(cid)["W1"]["state"] == "open"
    _ingest(cid, "settlement", recon("wechat", [], day(1), day(11)))
    assert _by_ref(cid)["W1"]["state"] == "closed_by_data"


def test_two_companies_items_never_mix(fresh_db):
    a, b = _company("a@corp.com"), _company("b@corp.com")
    res = _cb([("O1", day(5))], day(1), day(10))
    _ingest(a, "threeflow", res)
    _ingest(b, "threeflow", res)
    _ingest(b, "threeflow", _cb([], day(2), day(11)))       # closes b's O1 only
    ia, ib = operator_items.list_items(a)[0], operator_items.list_items(b)[0]
    assert ia["id"] != ib["id"]
    assert (ia["state"], ib["state"]) == ("open", "closed_by_data")
    assert operator_items.item_history(a, ib["id"]) == []
    assert operator_items.get_item(a, ib["id"]) is None
    assert operator_items.decide(a, ib["id"], "x") is None
    assert operator_items.snooze(a, ib["id"], 3) is None
    assert operator_items.undo_close(a, ib["id"]) is None


# ---------------------------------------------------------------------------
# 4. Ranking, freshness, wiring
# ---------------------------------------------------------------------------
def _item(i, amount, *, deadline=None, event_date=None, source="threeflow", currency=None):
    return {"id": i, "source_kind": source, "amount_now": amount, "currency": currency,
            "deadline": deadline, "event_date": event_date, "first_seen_at": None}


def test_rank_by_tier_then_money_then_age():
    today = day(10)
    items = [
        _item(1, 900, event_date=day(1).isoformat()),
        _item(2, 6000),                                       # tier 2: ≥ ¥5,000
        _item(3, 100, deadline=day(15).isoformat()),          # tier 1: due within 7 days
        _item(4, 900, event_date=day(3).isoformat()),
        _item(5, 50, deadline=day(2).isoformat()),            # tier 1: already past
        _item(6, 20000, deadline=day(30).isoformat()),        # far deadline: tier 2
        _item(7, -9000),                                      # money at stake is |amount|
    ]
    ranked = operator_items.rank_items(items, today=today, threshold=5000, deadline_days=7)
    assert [(it["id"], it["tier"]) for it in ranked] == \
        [(3, 1), (5, 1), (6, 2), (7, 2), (2, 2), (1, 3), (4, 3)]
    assert [it["rank"] for it in ranked] == list(range(1, 8))


def test_rank_converts_currencies_for_ordering_only():
    items = [_item(1, 1000, currency="USD"), _item(2, 5000)]
    ranked = operator_items.rank_items(items, today=day(1), threshold=5000,
                                       fx_to_cny={"usd": 7.1})
    assert [(it["id"], it["tier"], it["amount_now"]) for it in ranked] == \
        [(1, 2, 1000), (2, 2, 5000)]


def test_nothing_is_ever_totalled_across_sources():
    items = [_item(1, 100, source="settlement"), _item(2, 100, source="threeflow"),
             _item(3, 100, source="threeflow")]
    assert operator_items.counts_by_source(items) == {"settlement": 1, "threeflow": 2}
    for it in operator_items.rank_items(items, today=day(1)):
        assert not {k for k in it if "total" in k or "sum" in k}


def test_rank_uses_the_config_thresholds(monkeypatch):
    monkeypatch.setenv("OPERATOR_AMOUNT_THRESHOLD", "50")
    assert operator_items.rank_items([_item(1, 60)], today=day(1))[0]["tier"] == 2
    monkeypatch.setenv("OPERATOR_AMOUNT_THRESHOLD", "nonsense")
    assert operator_items.rank_items([_item(1, 60)], today=day(1))[0]["tier"] == 3


def test_a_source_past_eight_days_is_stale(fresh_db):
    cid = _company()
    run = _run(cid)
    operator_items.save_upload_coverage(cid, run, "threeflow", _range_cov(day(1), day(10)))
    uploaded = operator_items.business_today()      # the upload's date in APP_TIMEZONE
    fresh = operator_items.source_freshness(cid, today=uploaded + timedelta(days=8))
    stale = operator_items.source_freshness(cid, today=uploaded + timedelta(days=9))
    assert fresh == {"threeflow": {"latest_upload": uploaded.isoformat(), "stale": False}}
    assert stale["threeflow"]["stale"] is True


def test_cash_crunch_is_one_item_that_a_clean_plan_closes(fresh_db):
    cid = _company()
    crunch = {"crunch": {"week": 2, "date": day(9).isoformat(), "shortfall": 12000},
              "summary": {"as_of": day(1).isoformat()}}
    _ingest(cid, "cash", crunch)
    _ingest(cid, "cash", dict(crunch, summary={"as_of": day(2).isoformat()}))
    items = operator_items.list_items(cid, source_kind="cash")
    assert len(items) == 1 and items[0]["deadline"] == day(9).isoformat()
    assert operator_items.rank_items(items, today=day(2))[0]["tier"] == 1
    _ingest(cid, "cash", {"crunch": None, "summary": {"as_of": day(3).isoformat()}})
    assert operator_items.list_items(cid, source_kind="cash")[0]["state"] == "closed_by_data"


class _Memory:
    def __init__(self):
        self.lines = []

    def log(self, agent, text, type="info"):
        self.lines.append((type, text))


def test_an_ingest_failure_is_logged_and_never_raised(fresh_db, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("disk full")
    monkeypatch.setattr(operator_items, "ingest_run", boom)
    mem = _Memory()
    assert workflow_chassis.ingest_items(mem, 1, 2, "ar", {"exceptions": []}) is None
    assert mem.lines == [("info", "持续跟踪事项未能更新（RuntimeError）。")]


def test_unknown_sources_are_refused(fresh_db):
    with pytest.raises(ValueError):
        operator_items.ingest_run(1, 2, "payroll", {"exceptions": []})


def _write(path, rows, header):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=header)
        w.writeheader()
        w.writerows(rows)
    return str(path)


def test_a_settlement_run_ingests_its_items_and_links_the_worklist(fresh_db, tmp_path,
                                                                   monkeypatch):
    from agent_team import settlement_orchestrator
    from agent_team.memory import SharedMemory

    class _Router:
        def __init__(self, cost_listener=None, **kwargs):
            self.cost_listener = cost_listener

        def complete(self, **kwargs):
            return "# 对账报告\n\n## 核心结论\n- 应收 ¥100.00【1】。\n"

    monkeypatch.setattr(metrics_store, "REPORTS_DIR", str(tmp_path / "reports"))
    cid = _company()
    run_id = _run(cid)
    plat = [{"交易时间": "2026-06-01", "交易号": "WX1", "商户订单号": "M1", "状态": "SUCCESS",
             "订单金额": "100.00", "结算金额": "100.00", "手续费": "0.00"},
            {"交易时间": "2026-06-04", "交易号": "WX3", "商户订单号": "M3", "状态": "SUCCESS",
             "订单金额": "50.00", "结算金额": "50.00", "手续费": "0.00"}]
    files = {"platform": (_write(tmp_path / "p.csv", plat, list(plat[0])), "p.csv"),
             "bank": (_write(tmp_path / "b.csv", [{"交易日期": "2026-06-02", "收入金额": "100.00"},
                                                 {"交易日期": "2026-06-05", "收入金额": "50.00"}],
                             ["交易日期", "收入金额"]), "b.csv"),
             "ledger": (_write(tmp_path / "l.csv",
                               [{"商户订单号": "M1", "下单时间": "2026-06-01", "订单金额": "100.00"},
                                {"商户订单号": "M2", "下单时间": "2026-06-03", "订单金额": "80.00"}],
                               ["商户订单号", "下单时间", "订单金额"]), "l.csv")}
    mem = SharedMemory("jobitems", store_dir=str(tmp_path / "mem"), goal="对账")
    settlement_orchestrator.SettlementOrchestrator(
        mem, files, platform_key="generic", period_label="2026-06",
        llm=_Router(), company_id=cid, run_id=run_id).run()
    items = _by_ref(cid, "settlement")
    # M2 (in the ledger, not on the platform) is dated inside the window every file
    # reaches. M3 (on the platform, 06-04) is after the ledger's last day: not proven.
    assert "M2" in items and "M3" not in items
    assert all(it["latest_row_ref"].startswith("settlement_exceptions:")
               for it in items.values())
    row_ids = {int(it["latest_row_ref"].split(":")[1]) for it in items.values()}
    worklist = {e["id"] for e in metrics_store.list_settlement_exceptions(cid, run_id=run_id)}
    assert row_ids <= worklist


# ---------------------------------------------------------------------------
# 5. The simulated month
# ---------------------------------------------------------------------------
# Each day the seller exports the previous 30 days of 对账 and 三流合一 data and the full
# list of unpaid 应收 invoices, and uploads them. Background business is clean; planted
# problems follow the design doc's table. Day 5 is skipped and uploaded after day 20
# (late older file); day 9's files are uploaded again on day 10; day 15's platform file
# keeps every fifth row.
PLATFORM_HDR = ["交易时间", "交易号", "商户订单号", "状态", "订单金额", "结算金额", "手续费"]
BANK_HDR = ["交易日期", "收入金额"]
LEDGER_HDR = ["商户订单号", "下单时间", "订单金额"]
INVOICE_HDR = ["发票号", "客户编号", "客户名称", "开票日期", "到期日", "账期天数", "金额", "备注"]

REPEAT, OLD, BACK = "M-REPEAT", "M-OLD", "M-BACK"
OLD_DAY = -24           # 25 days before day 1: in the export until day 5, then gone
BLANKS = ((2, 300), (4, 500), (6, 700))      # ledger lines with no order number


def _orders_on(n):
    """The platform orders of day n: two background orders, plus planted ones."""
    rows = [(f"M{n:+03d}{k}", 1000 + n + (5 if k == "b" else 0)) for k in "ab"]
    rows += [(ref, amt) for ref, amt, d in ((REPEAT, 18400, 1), (OLD, 2600, OLD_DAY),
                                             (BACK, 1500, 3)) if d == n]
    return rows


def _settlement_files(tmp, n, *, cut=False):
    first = n - 29
    plat, ledger, batches = [], [], {}
    for d in range(first, n + 1):
        for ref, amt in _orders_on(d):
            plat.append({"交易时间": day(d).isoformat(), "交易号": "T" + ref,
                         "商户订单号": ref, "状态": "SUCCESS", "订单金额": f"{amt:.2f}",
                         "结算金额": f"{amt:.2f}", "手续费": "0.00"})
            batches[d] = batches.get(d, 0) + amt
            missing = (ref in (REPEAT, OLD)) or (ref == BACK and (n <= 5 or n >= 18))
            if not missing:
                ledger.append({"商户订单号": ref, "下单时间": day(d).isoformat(),
                               "订单金额": f"{amt:.2f}"})
    for d, amt in BLANKS:
        if first <= d <= n and not (d == 4 and n >= 10):     # one fixed on day 10
            ledger.append({"商户订单号": "", "下单时间": day(d).isoformat(),
                           "订单金额": f"{amt:.2f}"})
    # each day's batch arrives the next day; the bank export starts one day later
    bank = [{"交易日期": day(d + 1).isoformat(), "收入金额": f"{batches[d]:.2f}"}
            for d in range(first, n) if d in batches]
    if cut:
        plat = [r for i, r in enumerate(plat) if i % 5 == 0 and r["商户订单号"] != REPEAT]
    folder = tmp / f"recon-{n}{'-cut' if cut else ''}"
    return {"platform": (_write(folder / "platform.csv", plat, PLATFORM_HDR), "platform.csv"),
            "bank": (_write(folder / "bank.csv", bank, BANK_HDR), "bank.csv"),
            "ledger": (_write(folder / "ledger.csv", ledger, LEDGER_HDR), "ledger.csv")}


# 应收: (invoice, customer, issue day, amount by day, paid on day or None)
FIX, GROW, MID, SNZ = "I-FIX", "I-GROW", "I-MID", "I-SNZ"
PLANTED_AR = (
    (FIX, "C-A", -89, lambda n: 7000, 12),           # 90 days before day 1, paid day 12
    (GROW, "C-B", -50, lambda n: 3000 if n < 8 else 6000, None),
    (MID, "C-C", -45, lambda n: 4500, None),
    (SNZ, "C-D", -60, lambda n: 10000 if n < 4 else 11500, None),
)


def _ar_files(tmp, n):
    rows = []
    for d in range(n - 60, n + 1):                   # background: paid before they fall due
        if d + 25 > n:
            rows.append({"发票号": f"I{d:+03d}", "客户编号": f"C{d % 3}",
                         "客户名称": f"客户{d % 3}", "开票日期": day(d).isoformat(),
                         "到期日": day(d + 30).isoformat(), "账期天数": "", "金额": "2000",
                         "备注": ""})
    for inv, cust, issued, amount, paid in PLANTED_AR:
        if paid is None or n < paid:
            rows.append({"发票号": inv, "客户编号": cust, "客户名称": cust,
                         "开票日期": day(issued).isoformat(),
                         "到期日": day(issued + 30).isoformat(), "账期天数": "",
                         "金额": str(amount(n)), "备注": ""})
    return {"invoices": (_write(tmp / f"ar-{n}" / "invoices.csv", rows, INVOICE_HDR),
                         "invoices.csv")}


# 三流合一: an order on day d, customs and invoice on d+1, receipt on d+2. T-NOCUS never
# gets customs; T-AMT's invoice is ¥100 too high until it is corrected on day 11.
NOCUS, AMT = "T-NOCUS", "T-AMT"
TF_HDR = {
    "orders": ["订单号", "卖方", "买方", "金额", "币种", "数量", "日期"],
    "customs": ["报关单号", "订单号", "经营单位", "成交金额", "数量", "报关日期"],
    "invoices": ["发票号", "订单号", "销售方", "价税合计", "数量", "开票日期"],
    "receipts": ["订单号", "收款主体", "收款金额", "币种", "收款日期"],
}


def _threeflow_files(tmp, n):
    rows = {role: [] for role in TF_HDR}
    for d in range(n - 29, n + 1):
        refs = [f"T{d:+03d}"] + [r for r, on in ((NOCUS, 4), (AMT, 5)) if on == d]
        for ref in refs:
            rows["orders"].append({"订单号": ref, "卖方": "甲公司", "买方": "客户", "金额": "1000",
                                   "币种": "USD", "数量": "10", "日期": day(d).isoformat()})
            if d + 1 <= n and ref != NOCUS:
                rows["customs"].append({"报关单号": "BG" + ref, "订单号": ref, "经营单位": "甲公司",
                                        "成交金额": "1000", "数量": "10",
                                        "报关日期": day(d + 1).isoformat()})
            if d + 1 <= n:
                gross = "1100" if (ref == AMT and n < 11) else "1000"
                rows["invoices"].append({"发票号": "FP" + ref, "订单号": ref, "销售方": "甲公司",
                                         "价税合计": gross, "数量": "10",
                                         "开票日期": day(d + 1).isoformat()})
            if d + 2 <= n:
                rows["receipts"].append({"订单号": ref, "收款主体": "甲公司", "收款金额": "1000",
                                         "币种": "USD", "收款日期": day(d + 2).isoformat()})
    folder = tmp / f"tf-{n}"
    return {role: (_write(folder / f"{role}.csv", r, TF_HDR[role]), f"{role}.csv")
            for role, r in rows.items()}


def _upload(cid, source, files, n):
    """What an orchestrator's _persist does: save the worklist, the coverage, ingest."""
    run_id = metrics_store.create_run(cid, f"{source} day {n}", kind=RUN_KIND_RECON)
    if source == "settlement":
        result = settlement_engine.run_settlement(files, RECON_PACK)
        metrics_store.save_settlement_report(cid, run_id, result,
                                             platform=result["summary"].get("platform"))
    elif source == "ar":
        result = ar_aging_engine.run_ar_aging(files, AR_PACK, as_of=day(n).isoformat())
        metrics_store.save_ar_report(cid, run_id, result)
    else:
        result = threeflow_engine.run_threeflow(files)
        metrics_store.save_crossborder_report(cid, run_id, "threeflow", result)
    operator_items.save_upload_coverage(cid, run_id, source, result["coverage"])
    out = operator_items.ingest_run(cid, run_id, source, result, now=datetime.combine(
        day(n), datetime.min.time()))
    return run_id, out


@pytest.fixture(scope="module")
def _month_run(tmp_path_factory):
    """Run the whole month once per module; what each step reported, by (source, day)."""
    tmp_path = tmp_path_factory.mktemp("month")
    path = str(tmp_path / "brain.db")
    db.init_db(path)
    cid = _company()
    log, runs = {}, {}

    def go(source, files, n, tag=None):
        runs[(source, tag or n)], log[(source, tag or n)] = _upload(cid, source, files, n)

    for n in range(1, 31):
        if n == 5:
            continue                                  # uploaded late, after day 20
        if n == 10:
            go("settlement", _settlement_files(tmp_path, 9), 10, tag="again")
        go("settlement", _settlement_files(tmp_path, n, cut=(n == 15)), n)
        go("ar", _ar_files(tmp_path, n), n)
        go("threeflow", _threeflow_files(tmp_path, n), n)
        if n == 1:
            operator_items.snooze(cid, _by_ref(cid, "ar")[SNZ]["id"], 7, today=day(1))
        if n == 3:
            assert operator_items.wake_due(cid, today=day(3)) == 0
            ranks = operator_items.rank_items(
                operator_items.list_items(cid, source_kind="ar", states=["open"]), today=day(3))
            log["rank-day3"] = [it["ref"] for it in ranks]
        if n == 8:
            ranks = operator_items.rank_items(
                operator_items.list_items(cid, source_kind="ar", states=["open"]), today=day(8))
            log["rank-day8"] = [it["ref"] for it in ranks]
        if n == 20:
            go("settlement", _settlement_files(tmp_path, 5), 5, tag="late")
            go("ar", _ar_files(tmp_path, 5), 5, tag="late")
    return path, (cid, log, runs)


@pytest.fixture
def month(_month_run):
    path, data = _month_run
    db.init_db(path)        # other tests point the engine elsewhere in between
    return data


def _sightings(cid, item):
    return [(k, r) for k, r, _ in _events(cid, item_id=item["id"])
            if k in operator_items.SIGHTING_EVENTS]


def test_month_repeat_gap_is_one_item_seen_every_day(month):
    cid, log, runs = month
    items = [it for it in operator_items.list_items(cid, source_kind="settlement")
             if it["ref"] == REPEAT]
    assert len(items) == 1                                # never duplicated
    it = items[0]
    assert it["state"] == "open" and it["amount_now"] == 18400.0
    seen_on = [r for _, r in _sightings(cid, it)]
    expected = [runs[("settlement", n)] for n in range(1, 31) if n not in (5, 15)]
    assert seen_on == expected                            # every regular day, nothing else
    assert _sightings(cid, it)[0][0] == "new"


def test_month_fixed_invoice_closes_on_the_day_it_is_paid(month):
    cid, log, runs = month
    it = _by_ref(cid, "ar")[FIX]
    assert it["state"] == "closed_by_data"
    closes = [r for k, r, _ in _events(cid, item_id=it["id"]) if k == "closed_by_data"]
    assert closes == [runs[("ar", 12)]]                   # names the day-12 upload
    assert log[("ar", "late")]["reopened"] == 0           # the late day-5 file can't reopen it


def test_month_growing_invoice_is_the_same_item_and_moves_up(month):
    cid, log, runs = month
    it = _by_ref(cid, "ar")[GROW]
    kinds = [(k, r) for k, r in _sightings(cid, it) if k == "amount_changed"]
    assert kinds == [("amount_changed", runs[("ar", 8)])]
    assert (it["amount_first"], it["amount_now"]) == (3000.0, 6000.0)
    assert log["rank-day3"].index(GROW) > log["rank-day3"].index(MID)
    assert log["rank-day8"].index(GROW) < log["rank-day8"].index(MID)


def test_month_gap_leaving_the_window_stays_visible_and_never_closes(month):
    cid, log, runs = month
    it = _by_ref(cid, "settlement")[OLD]
    assert it["state"] == "out_of_window"
    kinds = [(k, r) for k, r, _ in _events(cid, item_id=it["id"])]
    assert ("out_of_window", runs[("settlement", 6)]) in kinds
    assert all(k != "closed_by_data" for k, _ in kinds)


def test_month_cut_off_export_holds_its_closures_and_the_next_day_releases_them(month):
    cid, log, runs = month
    cut = log[("settlement", 15)]
    assert cut["flags"] and cut["flags"][0]["role"] == "platform"
    assert (cut["closed"], cut["new"]) == (0, 0) and cut["held"] >= 1
    repeat = _by_ref(cid, "settlement")[REPEAT]
    kinds = [(k, r) for k, r, _ in _events(cid, item_id=repeat["id"])]
    assert ("held", runs[("settlement", 15)]) in kinds
    assert not operator_items.list_items(cid, states=["held"])   # day 16 saw them again
    assert log[("settlement", 16)]["closed"] == 0


def test_month_same_file_twice_changes_nothing(month):
    cid, log, runs = month
    again = log[("settlement", "again")]
    assert (again["status"], again["same_as_run"]) == ("same_file", runs[("settlement", 9)])
    assert _events(cid, run_id=runs[("settlement", "again")]) == []


def test_month_late_older_file_changes_nothing_newer(month):
    cid, log, runs = month
    for source in ("settlement", "ar"):
        late = log[(source, "late")]
        assert (late["closed"], late["reopened"], late["changed"], late["held"],
                late["out_of_window"]) == (0, 0, 0, 0, 0), source
    assert _by_ref(cid, "settlement")[OLD]["state"] == "out_of_window"
    assert _by_ref(cid, "settlement")[BACK]["state"] == "open"


def test_month_blank_references_make_one_weak_item(month):
    cid, log, runs = month
    weak = [it for it in operator_items.list_items(cid, source_kind="settlement")
            if it["key_strength"] == "weak"]
    assert len(weak) == 1
    assert weak[0]["state"] == "open" and weak[0]["amount_now"] == 1000.0   # 300 + 700
    assert weak[0]["amount_first"] == 300.0      # created on day 2, when the first line appeared


def test_month_reappearing_gap_is_reopened_with_both_events(month):
    cid, log, runs = month
    it = _by_ref(cid, "settlement")[BACK]
    kinds = [(k, r) for k, r, _ in _events(cid, item_id=it["id"])]
    assert ("closed_by_data", runs[("settlement", 6)]) in kinds
    assert ("reopened", runs[("settlement", 18)]) in kinds


def test_month_snoozed_invoice_wakes_when_it_grows(month):
    cid, log, runs = month
    it = _by_ref(cid, "ar")[SNZ]
    events = _events(cid, item_id=it["id"])
    assert ("snoozed", None, "user") in events
    assert ("woke", runs[("ar", 4)], "system") in events
    assert it["state"] == "open"


def test_month_threeflow_problems_open_and_close_with_the_data(month):
    cid, log, runs = month
    items = operator_items.list_items(cid, source_kind="threeflow")
    by_key = {it["item_key"]: it for it in items}
    assert by_key[f"{NOCUS}|缺流"]["state"] == "open"
    amt = by_key[f"{AMT}|金额不一致"]
    assert amt["state"] == "closed_by_data"
    closes = [r for k, r, _ in _events(cid, item_id=amt["id"]) if k == "closed_by_data"]
    assert closes == [runs[("threeflow", 11)]]
    # orders waiting a day or two for customs / receipts close when the flows arrive
    pending = [it for it in items if it["ref"] not in (NOCUS, AMT)]
    assert pending and all(it["state"] == "closed_by_data" for it in pending
                           if it["event_date"] < day(29).isoformat())


def test_month_has_no_duplicates_and_nothing_closed_by_mistake(month):
    cid, log, runs = month
    with db.session_scope() as s:
        keys = [(i.source_kind, i.item_key) for i in s.query(OperatorItem).filter_by(
            company_id=cid).all()]
    assert len(keys) == len(set(keys))
    # the only closures are the ones the plan makes: paid, fixed, and flows that arrived
    closed = {it["ref"] for it in operator_items.list_items(cid, states=["closed_by_data"])}
    assert {FIX, AMT} <= closed
    assert not closed & {REPEAT, OLD, BACK, GROW, MID, SNZ, NOCUS}
    # no run was ever held except the cut-off one
    held_runs = {r for k, r, _ in _events(cid) if k == "held"}
    assert held_runs == {runs[("settlement", 15)]}


def test_month_every_run_ingested_twice_changes_nothing(month):
    cid, log, runs = month
    before = _events(cid)
    for (source, tag), run_id in runs.items():
        with db.session_scope() as s:
            has_events = s.query(OperatorItemEvent).filter_by(run_id=run_id).first()
        if has_events is None:
            continue
        out = operator_items.ingest_run(cid, run_id, source, {"exceptions": [], "coverage": {}})
        assert out["status"] == "already_ingested"
    assert _events(cid) == before


def test_month_two_companies_with_the_same_references_never_mix(month, tmp_path):
    cid, log, runs = month
    other = _company("other@corp.com")
    before = operator_items.list_items(cid)
    for n in (1, 2, 3):
        _upload(other, "settlement", _settlement_files(tmp_path / "b", n), n)
    _upload(other, "settlement", _settlement_files(tmp_path / "b", 30), 30)
    assert operator_items.list_items(cid) == before
    mine = {it["id"] for it in before}
    theirs = operator_items.list_items(other)
    assert theirs and not mine & {it["id"] for it in theirs}
    assert any(it["ref"] == REPEAT for it in theirs)
