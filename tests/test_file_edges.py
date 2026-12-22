"""Platforms and banks cut each file by its own dates, and files arrive in any order.

The first days of an export hold payouts and papers for orders placed before it, so a
missing counterpart there is not a problem (对账 residual, 三流合一 缺流). The last days hold
orders whose papers are still on their way (三流合一 缺流, 退税 收汇缺失). An older file
uploaded after newer ones says nothing about what the newer ones already cover.
Found by the Company Lab months `file_edges` and `late_file`; the delays here vary, which
the Lab's do not. Hermetic: no network, no model calls.
"""
import os
import random
import sys
from datetime import date, datetime, timedelta

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from agent_team import (db, deliverables, metrics_store, operator_items,  # noqa: E402
                        rebate_engine, settlement_engine, settlement_templates,
                        threeflow_engine)
from agent_team.models import RUN_KIND_RECON  # noqa: E402

PACK = settlement_templates.load_pack("generic")         # money arrives the next day (T+1)
D0 = date(2026, 6, 1)


def iso(n):
    """Day n as an ISO date; day 1 is 2026-06-01."""
    return (D0 + timedelta(days=n - 1)).isoformat()


@pytest.fixture
def cid(tmp_path):
    db.init_db(str(tmp_path / "brain.db"))
    return metrics_store.get_or_create_company("boss@corp.com", company_name="Acme")


def items(cid):
    return {(it["ref"], it["cause"]): it for it in operator_items.list_items(cid)}


# ---------------------------------------------------------------------------
# 1. 对账: payouts for orders placed before the platform file
# ---------------------------------------------------------------------------
def sale(n, amount, fee="0"):
    return {"交易时间": iso(n), "商户订单号": f"M{n}", "状态": "SUCCESS", "订单金额": str(amount),
            "结算金额": str(amount), "手续费": fee, "退款金额": "0"}


def credit(n, amount):
    return {"交易日期": iso(n), "收入金额": str(amount)}


def recon(sales, credits):
    ledger = [{"商户订单号": s["商户订单号"], "下单时间": s["交易时间"], "订单金额": s["订单金额"]}
              for s in sales]
    return settlement_engine.reconcile_records(
        {"platform": sales, "bank": credits, "ledger": ledger}, PACK)


def residual(result):
    return [e["amount"] for e in result["exceptions"] if e["layer"] == "L3"]


def test_a_payout_for_an_order_before_the_file_is_not_a_gap():
    out = recon([sale(1, 100), sale(2, 200), sale(3, 300)],
                [credit(1, 77), credit(2, 100), credit(3, 200)])     # day 1 pays day 0's order
    s = out["summary"]
    assert residual(out) == [] and s["未解释差异"] == 0
    assert (s["到账"], s["更早订单到账"], s["在途金额"]) == (377, 77, 300)
    # the figures a reader sees still add up
    assert s["实收"] - (s["到账"] - s["更早订单到账"]) - s["在途金额"] == s["未解释差异"]
    assert out["buckets"]["L3"]["单边挂账对方"] == 0
    assert any("更早订单" in f and "77.00【" in f for f in out["facts_block"])


def test_a_payout_that_really_is_missing_or_short_is_still_reported():
    sales = [sale(1, 100), sale(2, 200), sale(3, 300)]
    assert residual(recon(sales, [credit(1, 77), credit(3, 200)])) == [100]
    assert residual(recon(sales, [credit(1, 77), credit(2, 100), credit(3, 150)])) == [50]
    # money that belongs to no order, after the first days, is still unexplained
    assert residual(recon(sales, [credit(2, 100), credit(3, 200), credit(3, 40)])) == [-40]


def test_equal_payouts_are_matched_to_the_orders_that_can_own_them():
    out = recon([sale(n, 99) for n in range(1, 6)], [credit(n, 99) for n in range(1, 6)])
    assert residual(out) == []
    assert out["summary"]["更早订单到账"] == 99


def test_a_platform_that_pays_the_same_day_keeps_its_first_payout():
    out = recon([sale(1, 100), sale(2, 200)], [credit(1, 100), credit(3, 200)])
    assert residual(out) == [] and "更早订单到账" not in out["summary"]


def test_without_earlier_payouts_the_result_has_no_new_line():
    out = recon([sale(1, 100), sale(2, 200)], [credit(2, 100)])
    assert "更早订单到账" not in out["summary"]
    assert not any("更早订单" in f for f in out["facts_block"])


def test_the_downloaded_ledger_lists_the_earlier_payouts(tmp_path):
    from openpyxl import load_workbook
    out = recon([sale(1, 100), sale(2, 200)], [credit(1, 77), credit(2, 100)])
    path = tmp_path / "ledger.xlsx"
    deliverables.build_settlement_ledger(out, str(path))
    rows = {r[0]: r[1] for r in load_workbook(path)["对账汇总"].iter_rows(values_only=True)}
    assert rows["更早订单到账"] == 77 and rows["未解释差异"] == 0


# ---------------------------------------------------------------------------
# 2. 三流合一: papers of orders placed before the orders file
# ---------------------------------------------------------------------------
def papers(orders, start, end):
    """The four exports of days start..end, each cut by its own dates.
    orders = {ref: dict(day, customs, invoice, receipt days; None = never; total, no_order)}"""
    out = {"orders": [], "customs": [], "invoices": [], "receipts": []}
    for ref, o in orders.items():
        if start <= o["day"] <= end and not o.get("no_order"):
            out["orders"].append({"订单号": ref, "卖方": "甲", "金额": "100", "数量": "1",
                                  "日期": iso(o["day"])})
        for role, row in (
                ("customs", {"经营单位": "甲", "成交金额": "100", "数量": "1", "报关日期": 0}),
                ("invoices", {"销售方": "甲", "价税合计": o.get("total", "100"), "开票日期": 0}),
                ("receipts", {"收款主体": "甲", "收款金额": "100", "收款日期": 0})):
            n = o[role]
            if n is not None and start <= n <= end:
                out[role].append({"订单号": ref, **row, list(row)[-1]: iso(n)})
    return out


def trade(day, customs=1, invoices=1, receipts=2, **extra):
    lag = dict(customs=customs, invoices=invoices, receipts=receipts)
    return dict(extra, day=day, **{k: None if v is None else day + v for k, v in lag.items()})


def exports(orders, start, end):
    """The 退税 files of the same trades: customs on the order's day, then the settled
    receipt. `unsettled` money has arrived but is not converted yet."""
    out = {"input_invoices": [], "exports": [], "receipts": []}
    for n in range(start, end + 1):
        out["input_invoices"].append({"发票号": f"F{n}", "价税合计": "11300", "税额": "1300",
                                      "税率": "13%", "开票日期": iso(n)})
    for ref, o in orders.items():
        if start <= o["day"] <= end:
            out["exports"].append({"报关单号": f"B-{ref}", "订单号": ref, "出口额": "100",
                                   "退税率": "13%", "报关日期": iso(o["day"])})
        if o["receipts"] is not None and start <= o["receipts"] <= end:
            out["receipts"].append({"订单号": ref, "收汇金额": "100", "结汇日期": iso(o["receipts"]),
                                    "已结汇金额": "0" if o.get("unsettled") else "100"})
    return out


# The two workflows that wait for a payment: (engine, its files, the problem's cause)
FLOWS = {"threeflow": (threeflow_engine, papers, "缺流"),
         "rebate": (rebate_engine, exports, "收汇缺失")}
both_flows = pytest.mark.parametrize("flow", FLOWS)


def check(orders, start, end, flow="threeflow"):
    engine, files, _ = FLOWS[flow]
    return engine.check_records(files(orders, start, end))


def upload(cid, orders, end, start=None, flow="threeflow"):
    result = check(orders, end - 29 if start is None else start, end, flow)
    run = metrics_store.create_run(cid, f"day {end}", kind=RUN_KIND_RECON)
    metrics_store.save_crossborder_report(cid, run, flow, result)
    operator_items.save_upload_coverage(cid, run, flow, result["coverage"])
    return operator_items.ingest_run(cid, run, flow, result)


def varying(seed, first=-60, last=60):
    """One order a day whose papers take 0-3 days and whose money takes 1-14 days."""
    r = random.Random(seed)
    return {f"T{n}": trade(n, r.randint(0, 3), r.randint(0, 3), r.randint(1, 14))
            for n in range(first, last + 1)}


def test_the_engine_says_which_orders_may_predate_its_file():
    orders = {f"T{n}": trade(n) for n in range(-3, 21)}
    orders["LOST"] = trade(15, customs=4, no_order=True)
    out = threeflow_engine.check_records(papers(orders, 1, 20))
    place = {e["ref"]: e.get("order") for e in out["exceptions"] if e["cause"] == "缺流"}
    assert place["T0"] == place["T-1"] == "maybe_earlier"
    assert place["LOST"] == "absent"
    assert place["T20"] is None                           # its order is in the file
    dated = {e["ref"]: e["event_date"] for e in out["exceptions"]}
    assert dated["LOST"] == iso(16)                       # its earliest paper, the invoice
    detail = {e["ref"]: e["detail"] for e in out["exceptions"]}
    assert "可能更早" in detail["T0"] and "可能更早" not in detail["LOST"]
    assert {o["ref"] for o in out["orders"]} == {f"T{n}" for n in range(1, 21)}


@pytest.mark.parametrize("seed", range(4))
@pytest.mark.parametrize("every", (1, 7))
def test_a_clean_month_with_varying_delays_lists_no_older_order(cid, seed, every):
    orders = varying(seed)
    for end in range(1, 31, every):
        upload(cid, orders, end)
        # Weekly files solve many at once, which the seller is asked to confirm ("held").
        listed = {ref for (ref, _), it in items(cid).items()
                  if it["state"] not in ("closed_by_data", "held")}
        # at most the papers still on their way for orders the files do contain
        late = {ref for ref, o in orders.items()
                if o["day"] >= -28 and max(o["customs"], o["invoices"], o["receipts"]) > end}
        assert listed <= late, (end, listed - late)


def test_a_solved_problem_is_not_reopened_when_its_order_leaves_the_file(cid):
    orders = {f"T{n}": trade(n) for n in range(-60, 61)}
    orders["SLOW"] = trade(-20, receipts=25)              # paid on day 5, long after its order
    for end in range(1, 16):
        upload(cid, orders, end)
    slow = items(cid)["SLOW", "缺流"]
    assert slow["state"] == "closed_by_data"
    kinds = [e["kind"] for e in operator_items.item_history(cid, slow["id"])]
    assert "reopened" not in kinds


def test_an_order_with_a_late_payment_is_remembered_after_it_leaves_the_file(cid):
    """Complete from the first upload, so never an item. Its payment stays in the file for
    two weeks after the order has left it, far longer than any other order's."""
    orders = {f"T{n}": trade(n) for n in range(-60, 61)}
    orders["SLOW"] = trade(-20, receipts=15)
    for end in range(1, 31):
        upload(cid, orders, end)
    assert ("SLOW", "缺流") not in items(cid)


def test_an_order_that_really_is_missing_is_listed_and_stays(cid):
    orders = varying(9)
    orders["LOST"] = trade(10, 0, 1, 3, no_order=True)
    for end in range(1, 31):
        upload(cid, orders, end)
        it = items(cid).get(("LOST", "缺流"))
        assert it is None if end < 10 else it is not None or end < 14, end
        assert it is None or it["state"] == "open"        # listed once every file reaches it


def test_an_order_deleted_from_the_file_is_still_a_problem(cid):
    orders = {f"T{n}": trade(n) for n in range(-60, 61)}
    upload(cid, orders, 20)
    orders["T5"]["no_order"] = True                       # yesterday's export had it
    upload(cid, orders, 21)
    assert items(cid)["T5", "缺流"]["state"] == "open"


def test_a_problem_whose_order_leaves_the_file_goes_out_of_window_with_its_date(cid):
    orders = {f"T{n}": trade(n) for n in range(-60, 61)}
    orders["BAD"] = trade(-20, 9, 1, 12, total="130")     # its customs form comes after the invoice
    for end in range(1, 25):
        upload(cid, orders, end)
        it = items(cid)["BAD", "金额不一致"]
        assert it["event_date"] == iso(-20)
        assert it["state"] == ("open" if end - 29 <= -20 else "out_of_window"), end


def test_no_orders_file_still_reports_every_missing_order(cid):
    orders = {f"T{n}": trade(n, 0, 0, 0, no_order=True) for n in range(1, 6)}
    upload(cid, orders, 20)
    assert {ref for ref, _ in items(cid)} == set(orders)


# ---------------------------------------------------------------------------
# 3. 三流合一 and 退税: papers and payments still on their way at the end of the files
# ---------------------------------------------------------------------------
def missing(result):
    return {e["ref"]: e for e in result["exceptions"] if e["cause"] in ("缺流", "收汇缺失")}


def test_the_engine_says_which_papers_may_still_be_on_their_way():
    orders = {f"T{n}": trade(n) for n in range(1, 31)}
    orders["OVERDUE"] = trade(20, receipts=None)
    orders["HALF"] = trade(29, invoices=None, receipts=9)     # the invoice is late, the money is not
    found = missing(threeflow_engine.check_records(papers(orders, 1, 30)))
    waiting = {ref for ref, e in found.items() if e.get("waiting")}
    assert waiting == {"T29", "T30"} and set(found) == waiting | {"OVERDUE", "HALF"}
    assert "可能仍在路上" in found["T30"]["detail"]
    assert "可能仍在路上" not in found["OVERDUE"]["detail"]


@both_flows
def test_one_very_late_payment_does_not_stretch_the_usual_delay(flow):
    orders = {f"T{n}": trade(n) for n in range(1, 31)}
    orders["T2"] = trade(2, receipts=25)
    orders["OVERDUE"] = trade(20, receipts=None)
    found = missing(check(orders, 1, 30, flow))
    assert not found["OVERDUE"].get("waiting") and found["T30"]["waiting"]


@both_flows
def test_one_very_late_payment_among_few_orders_does_not_either(flow):
    orders = {f"T{n}": trade(n) for n in range(1, 31, 4)}     # eight orders
    orders["T5"] = trade(5, receipts=24)
    orders["OVERDUE"] = trade(20, receipts=None)
    found = missing(check(orders, 1, 30, flow))
    assert not found["OVERDUE"].get("waiting") and found["T29"]["waiting"]


@both_flows
def test_payments_that_stop_altogether_are_noticed(flow):
    """The payments file then ends early, which must not read as "not due yet"."""
    orders = {f"T{n}": trade(n, receipts=2 if n <= 10 else None) for n in range(1, 31)}
    found = missing(check(orders, 1, 30, flow))
    assert {ref for ref, e in found.items() if not e.get("waiting")} == \
        {f"T{n}" for n in range(11, 29)}


@both_flows
def test_the_first_of_several_payments_is_the_one_that_counts(flow):
    engine, files, _ = FLOWS[flow]
    orders = {f"T{n}": trade(n) for n in range(1, 31)}
    orders["OVERDUE"] = trade(20, receipts=None)
    both = files(orders, 1, 30)
    rest = files({ref: dict(o, receipts=o["day"] + 20) for ref, o in orders.items()}, 1, 30)
    both["receipts"] += rest["receipts"][:-1]                 # the second half of each order
    both["receipts"] = [r for r in both["receipts"] if r["订单号"] != "OVERDUE"]
    assert not missing(engine.check_records(both))["OVERDUE"].get("waiting")


@both_flows
def test_days_without_orders_still_count(flow):
    orders = {f"T{n}": trade(n) for n in range(1, 21)}        # no sales after day 20
    orders["OVERDUE"] = trade(20, receipts=None)
    found = missing(check(orders, 1, 30, flow))
    assert set(found) == {"OVERDUE"} and not found["OVERDUE"].get("waiting")


def test_a_kind_of_paper_that_was_not_uploaded_is_not_on_its_way():
    files = papers({f"T{n}": trade(n, 0, 0, 0) for n in range(1, 11)}, 1, 10)
    files["receipts"] = []
    found = missing(threeflow_engine.check_records(files))
    assert len(found) == 10 and not any(e.get("waiting") for e in found.values())


@both_flows
@pytest.mark.parametrize("every", (1, 7))
def test_a_busy_clean_month_neither_lists_nor_asks(cid, flow, every):
    """Three orders a day, money after 1-14 days. Only an order later than nearly all the
    others may show up; none pile up behind the mass-closure question."""
    r = random.Random(5)
    orders = {f"T{n}.{i}": trade(n, r.randint(0, 3), r.randint(0, 3), r.randint(1, 14))
              for n in range(-60, 61) for i in range(3)}
    for end in range(1, 31, every):
        out = upload(cid, orders, end, flow=flow)
        states = [it["state"] for it in items(cid).values()]
        assert states.count("open") <= 3 and "held" not in states, end
        assert out["waiting"] >= 5
        assert "可能仍在路上" in operator_items.describe(out)


@both_flows
@pytest.mark.parametrize("every", (1, 7))
def test_a_paper_that_never_comes_is_listed_once_it_is_later_than_usual(cid, flow, every):
    orders = {f"T{n}": trade(n) for n in range(-60, 61)}      # money after two days
    orders["NEVER"] = trade(8, receipts=None)
    for end in range(1, 31, every):
        upload(cid, orders, end, flow=flow)
        it = items(cid).get(("NEVER", FLOWS[flow][2]))
        assert (it is not None) == (end >= 10), end
        assert it is None or (it["state"], it["event_date"]) == ("open", iso(8))


@both_flows
def test_a_listed_problem_stays_listed_when_payments_slow_down(cid, flow):
    orders = {f"T{n}": trade(n) for n in range(-60, 61)}
    orders["NEVER"] = trade(8, receipts=None)
    upload(cid, orders, 10, flow=flow)
    assert items(cid)["NEVER", FLOWS[flow][2]]["state"] == "open"
    slow = {ref: dict(o, receipts=o["day"] + 12) if ref != "NEVER" else o
            for ref, o in orders.items()}
    upload(cid, slow, 11, flow=flow)
    assert items(cid)["NEVER", FLOWS[flow][2]]["state"] == "open"


@both_flows
def test_an_order_that_leaves_the_files_while_waiting_is_not_lost(cid, flow):
    """Monthly files that do not overlap: the next one starts after the order."""
    orders = {f"T{n}": trade(n) for n in range(1, 61)}        # T29, T30 are paid next month
    orders["NEVER"] = trade(29, receipts=None)
    assert upload(cid, orders, 30, start=1, flow=flow)["waiting"] == 3
    assert items(cid) == {}
    upload(cid, orders, 60, start=31, flow=flow)
    never = items(cid)["NEVER", FLOWS[flow][2]]
    assert (never["state"], never["event_date"]) == ("out_of_window", iso(29))
    assert set(items(cid)) == {("NEVER", FLOWS[flow][2])}
    upload(cid, orders, 62, start=33, flow=flow)                         # and it is raised only once
    assert len(operator_items.item_history(cid, never["id"])) == 2


@both_flows
def test_a_cut_off_file_in_between_does_not_lose_it_either(cid, flow):
    orders = {f"T{n}": trade(n) for n in range(1, 61)}
    orders["NEVER"] = trade(29, receipts=None)
    upload(cid, orders, 30, start=1, flow=flow)
    few = {ref: o for ref, o in orders.items() if o["day"] in (30, 31, 57)}
    assert upload(cid, few, 59, start=30, flow=flow)["flags"]
    assert items(cid) == {}                                   # that file proves nothing
    upload(cid, orders, 59, start=30, flow=flow)
    assert {k: it["state"] for k, it in items(cid).items()} == {("NEVER", FLOWS[flow][2]): "out_of_window"}


@both_flows
def test_an_order_whose_papers_an_overlapping_file_showed_is_not_raised_later(cid, flow):
    orders = {f"T{n}": trade(n) for n in range(1, 91)}
    for start in (1, 15, 45):       # T29 and T30 wait in the first file, not in the second
        upload(cid, orders, start + 29, start=start, flow=flow)
    assert items(cid) == {}


@both_flows
def test_an_order_cancelled_while_it_waits_is_not_raised(cid, flow):
    orders = {f"T{n}": trade(n) for n in range(1, 61)}
    orders["CANCELLED"] = trade(29, receipts=None)
    upload(cid, orders, 30, flow=flow)
    del orders["CANCELLED"]                                   # gone from files that cover it
    for end in (31, 35):
        upload(cid, orders, end, flow=flow)
    assert items(cid) == {}


@both_flows
def test_orders_still_in_the_files_are_not_raised_when_another_file_starts_later(cid, flow):
    """A young seller: the first payment comes two weeks after the first order."""
    orders = {f"T{n}": trade(n, receipts=14) for n in range(1, 61)}
    for end in (16, 17, 20, 24, 18):                          # the last one is uploaded late
        upload(cid, orders, end, flow=flow)
        assert items(cid) == {}, end


@both_flows
def test_a_late_old_file_does_not_wait(cid, flow):
    orders = {f"T{n}": trade(n) for n in range(1, 61)}
    orders["NEVER"] = trade(29, receipts=None)
    upload(cid, orders, 60, start=31, flow=flow)
    upload(cid, orders, 30, start=1, flow=flow)                          # nothing later will judge it
    # T29 and T30 have their papers in the newer file
    assert {k: it["state"] for k, it in items(cid).items()} == {("NEVER", FLOWS[flow][2]): "out_of_window"}


def test_rebate_marks_payments_not_due_yet_and_changes_no_figure():
    orders = {f"T{n}": trade(n, receipts=10) for n in range(1, 31)}
    orders["OVERDUE"] = trade(12, receipts=None)
    out = check(orders, 1, 30, "rebate")
    found = missing(out)
    assert {ref for ref, e in found.items() if e.get("waiting")} == {f"T{n}" for n in range(21, 31)}
    assert set(found) - {f"T{n}" for n in range(21, 31)} == {"OVERDUE"}
    assert "可能仍在路上" in found["T30"]["detail"]
    assert "可能仍在路上" not in found["OVERDUE"]["detail"]
    s = out["summary"]
    assert (s["收汇状态"], s["出口额合计"], s["可退税额"], s["异常数"]) == ("已收汇20/总31", 3100, 403, 11)


def test_rebate_money_that_is_not_settled_yet_waits_like_a_payment():
    orders = {f"T{n}": trade(n, receipts=5) for n in range(1, 31)}
    orders["NEW"], orders["OLD"] = (trade(n, receipts=1, unsettled=True) for n in (28, 8))
    found = missing(check(orders, 1, 30, "rebate"))
    assert found["NEW"]["waiting"] and not found["OLD"].get("waiting")


def test_rebate_money_that_came_next_month_but_is_not_settled_is_still_raised(cid):
    orders = {f"T{n}": trade(n) for n in range(1, 61)}
    orders["NEVER"] = trade(29, unsettled=True)
    upload(cid, orders, 30, start=1, flow="rebate")
    upload(cid, orders, 60, start=31, flow="rebate")
    assert {ref: it["state"] for (ref, _), it in items(cid).items()} == {"NEVER": "out_of_window"}


def test_rebate_export_without_an_order_number_never_waits():
    """No receipt can ever be matched to it, however long the seller waits."""
    files = exports({f"T{n}": trade(n, receipts=5) for n in range(1, 31)}, 1, 30)
    files["exports"].append({"报关单号": "B-NOREF", "订单号": "", "出口额": "100", "退税率": "13%",
                             "报关日期": iso(30)})
    assert not missing(rebate_engine.check_records(files))["B-NOREF"].get("waiting")


# ---------------------------------------------------------------------------
# 4. An older file uploaded after newer ones
# ---------------------------------------------------------------------------
def ranged(refs, start, end, role="orders"):
    return {"exceptions": [{"ref": r, "cause": "缺流", "severity": "高", "amount": 100,
                            "event_date": iso(n)} for r, n in refs],
            "coverage": {"kind": "range", "as_of": None, "files": [
                {"role": role, "file": "o.csv", "date_from": iso(start), "date_to": iso(end),
                 "row_count": 10, "dated_rows": 10, "digest": None}]}}


def unpaid(refs, as_of):
    return {"exceptions": [{"layer": "AR", "cause": "逾期", "grade": "确定", "amount": 100,
                            "customer_ref": "C", "invoice_ref": r, "event_date": iso(n)}
                           for r, n in refs],
            "summary": {"as_of": iso(as_of)},
            "coverage": {"kind": "complete", "as_of": iso(as_of), "files": [
                {"role": "invoices", "file": "i.csv", "date_from": iso(-90), "date_to": iso(as_of),
                 "row_count": 10, "dated_rows": 10, "digest": None}]}}


def put(cid, source, result, **kw):
    run = metrics_store.create_run(cid, "run", kind=RUN_KIND_RECON)
    operator_items.save_upload_coverage(cid, run, source, result["coverage"])
    if source == "settlement":
        metrics_store.save_settlement_report(cid, run, result, platform=kw["scope"])
    return operator_items.ingest_run(cid, run, source, result, **kw)


def test_a_late_file_does_not_list_what_newer_files_show_was_fixed(cid):
    put(cid, "threeflow", ranged([], 1, 20))
    out = put(cid, "threeflow", ranged([("FIXED", 5)], -20, 10))
    assert (out["new"], out["older"]) == (0, 1) and items(cid) == {}
    put(cid, "ar", unpaid([], 20))
    out = put(cid, "ar", unpaid([("PAID", 2)], 10))
    assert (out["new"], out["older"]) == (0, 1) and items(cid) == {}


def test_a_late_file_keeps_problems_older_than_any_newer_file(cid):
    """An old month uploaded for the first time: nothing newer speaks about its days."""
    put(cid, "threeflow", ranged([("NOW", 40)], 31, 60))
    out = put(cid, "threeflow", ranged([("OLD", 5)], 1, 30))
    assert out["new"] == 1
    old = items(cid)["OLD", "缺流"]
    assert old["state"] == "out_of_window"                # to look at, not one of today's five
    assert items(cid)["NOW", "缺流"]["state"] == "open"
    assert [e["kind"] for e in operator_items.item_history(cid, old["id"])] == \
        ["new", "out_of_window"]


@pytest.mark.parametrize("source, empty, problem", (
    ("ar", lambda end: unpaid([], end), lambda end: unpaid([("NEW", 5)], end)),
    ("threeflow", lambda end: ranged([], 1, end), lambda end: ranged([("NEW", 5)], 1, end))))
def test_one_mistyped_future_date_does_not_silence_later_uploads(cid, source, empty, problem):
    """A row dated 2062 makes a file look newer than everything uploaded after it."""
    def on(n, result):
        return put(cid, source, result, now=datetime.fromisoformat(iso(n) + "T04:00:00"))

    on(20, problem(20))
    on(20, empty(13000))                                  # reaches the year 2062
    assert {it["state"] for it in items(cid).values()} == {"closed_by_data"}
    out = on(21, problem(21))
    assert out["older"] == 0 and {it["state"] for it in items(cid).values()} == {"open"}
    # nor a problem no earlier file had
    late = problem(22)
    late["exceptions"].append(dict(late["exceptions"][0], ref="B", invoice_ref="B"))
    assert on(22, late)["new"] == 1


def test_a_server_clock_that_runs_behind_still_lists_problems(cid):
    behind = datetime.fromisoformat(iso(-30) + "T04:00:00")
    put(cid, "threeflow", ranged([("A", 5)], 1, 20), now=behind)
    assert items(cid)["A", "缺流"]["state"] == "open"
    put(cid, "threeflow", ranged([], 1, 21), now=behind)
    assert items(cid)["A", "缺流"]["state"] == "closed_by_data"


def test_a_file_of_the_same_dates_or_another_platform_is_not_late(cid):
    put(cid, "threeflow", ranged([], 1, 20))
    assert put(cid, "threeflow", ranged([("A", 5)], 1, 20))["new"] == 1   # a corrected export
    gap = {"layer": "L1", "bucket": "单边挂账(对方)", "cause": "未解释", "amount": 5,
           "platform_ref": "P1", "event_date": iso(5)}
    put(cid, "settlement", dict(ranged([], 1, 20), exceptions=[]), scope="wechat")
    late = dict(ranged([], 1, 10), exceptions=[gap])
    assert put(cid, "settlement", late, scope="alipay")["new"] == 1
    assert put(cid, "settlement", late, scope="wechat")["new"] == 0
