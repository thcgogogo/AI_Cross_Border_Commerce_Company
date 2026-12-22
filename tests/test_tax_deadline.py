"""
test_tax_deadline.py — 退税: an export that is not paid for by 30 April of the next year.

  - the rule itself, and the deadline the engine puts on each unpaid export;
  - a year of weekly 30-day files: an unpaid export leaves the files within weeks and is
    raised again before its deadline, while one that was paid in between is closed;
  - what must not lose a deadline: an upload without the 收汇 file, the usual-delay wait,
    an item listed before deadlines were recorded, a snooze;
  - the page and the 晨报 say what the deadline means.

Hermetic: generated records, no network, no model calls.

    .venv/bin/python -m pytest tests/test_tax_deadline.py -v
"""
import os
import sys
from datetime import date, datetime, timedelta

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from agent_team import (db, metrics_store, operator_digest, operator_items,  # noqa: E402
                        operator_today, rebate_engine, threeflow_engine)
from agent_team.models import RUN_KIND_RECON, OperatorItem  # noqa: E402

DUE = date(2027, 4, 30)
UNPAID = "收汇缺失"


@pytest.fixture
def cid(tmp_path):
    db.init_db(str(tmp_path / "brain.db"))
    return metrics_store.get_or_create_company("boss@corp.com", company_name="Acme")


def _at(day):
    """10:00 in the seller's timezone on that day, as the naive UTC the app stores."""
    return datetime(day.year, day.month, day.day, 2)


def _export(ref, day, fob=20000, customs=None):
    return {"订单号": ref, "报关单号": customs or f"C{ref}{day:%m%d}", "出口额": str(fob),
            "退税率": "0.13", "报关日期": day.isoformat() if day else ""}


def _receipt(ref, day, settled=20000):
    return {"订单号": ref, "收汇金额": "20000", "已结汇金额": str(settled),
            "结汇日期": day.isoformat()}


def _save(cid, kind, result, on):
    run_id = metrics_store.create_run(cid, kind, kind=RUN_KIND_RECON)
    metrics_store.save_crossborder_report(cid, run_id, kind, result)
    operator_items.save_upload_coverage(cid, run_id, kind, result["coverage"])
    return operator_items.ingest_run(cid, run_id, kind, result, now=_at(on))


def _upload(cid, on, unpaid=(), paid_late=(), *, span=30, lag=12, receipts=True, exports=True,
            more_exports=(), now=None):
    """One 退税 upload of the `span` days up to `on`: an export every day, each paid after
    `lag` days. `unpaid` = {ref: export date} never paid for; `paid_late` = {ref: date}.
    `now` is the day of the upload, when it is not `on`."""
    unpaid, paid_late = dict(unpaid), dict(paid_late)
    first = on - timedelta(days=span - 1)
    days = [first + timedelta(days=i) for i in range(span)]
    named = {d: r for r, d in unpaid.items()}
    records = {"input_invoices": [{"发票号": f"I{d}", "税额": "9999", "税率": "0.13",
                                   "开票日期": d.isoformat()} for d in days]}
    if exports:
        records["exports"] = [_export(named.get(d, f"E{d}"), d) for d in days] + list(more_exports)
    if receipts:
        shipped = [d - timedelta(days=lag) for d in days]
        records["receipts"] = (
            [_receipt(f"E{d}", d + timedelta(days=lag)) for d in shipped if d not in named]
            + [_receipt(r, d) for r, d in paid_late.items() if first <= d <= on])
    return _save(cid, "rebate", rebate_engine.check_records(records), now or on)


def _item(cid, ref, cause=UNPAID):
    return next((it for it in operator_items.list_items(cid)
                 if it["ref"] == ref and it["cause"] == cause), None)


def _page(cid, on):
    return operator_today.build(cid, today=on, now=_at(on))


def _refs(items):
    return [it["ref"] for it in items]


def _look(page):
    return _refs(page["needs_look"]["out_of_window"])


# ---------------------------------------------------------------------------
# The rule
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("exported, due", [
    (date(2026, 1, 1), DUE), (date(2026, 12, 31), DUE),
    (date(2027, 1, 1), date(2028, 4, 30)), (date(2025, 6, 1), date(2026, 4, 30)),
    (None, None), (date(9999, 12, 31), None),
])
def test_payment_is_due_by_30_april_of_the_year_after_the_export(exported, due):
    assert rebate_engine.payment_deadline(exported) == due


def test_the_engine_dates_each_unpaid_export_and_nothing_else():
    result = rebate_engine.check_records({
        "exports": [_export("PAID", date(2026, 6, 1)), _export("OPEN", date(2026, 6, 2)),
                    _export("", date(2025, 12, 31), customs="NOREF"),
                    _export("NODATE", None, customs="C9"),
                    dict(_export("RATE", date(2026, 6, 3)), 退税率="")],
        "receipts": [_receipt("PAID", date(2026, 6, 9)), _receipt("RATE", date(2026, 6, 9))],
        "input_invoices": []})
    got = {(e["ref"], e["cause"]): e.get("deadline") for e in result["exceptions"]}
    assert got[("OPEN", UNPAID)] == "2027-04-30"
    assert got[("NOREF", UNPAID)] == "2026-04-30"
    assert got[("NODATE", UNPAID)] is None
    assert [k for k, v in got.items() if v and k[1] != UNPAID] == []
    detail = {e["ref"]: e["detail"] for e in result["exceptions"] if e["cause"] == UNPAID}
    assert "收汇截止 2027-04-30" in detail["OPEN"] and "收汇截止" not in detail["NODATE"]


def test_an_order_shipped_in_parts_takes_the_earliest_deadline_known(cid):
    on = date(2027, 1, 20)
    parts = {"SPLIT": (date(2027, 1, 2), date(2026, 12, 30)), "HALF": (None, date(2026, 12, 29))}
    records = {"exports": [_export(ref, d, customs=f"C{ref}{i}") for ref, days in parts.items()
                           for i, d in enumerate(days)] + [_export("LAST", on)],
               "receipts": [_receipt("X", date(2026, 12, 1)), _receipt("Y", on)]}
    _save(cid, "rebate", rebate_engine.check_records(records), on)
    for ref in parts:
        item = _item(cid, ref)
        assert (item["deadline"], item["amount_now"]) == ("2027-04-30", 40000.0), ref


# ---------------------------------------------------------------------------
# A year of weekly 30-day files
# ---------------------------------------------------------------------------
def test_an_unpaid_export_comes_back_before_its_deadline_and_a_paid_one_does_not(cid):
    unpaid = {"NEVER": date(2026, 6, 10), "LATE": date(2026, 6, 12), "DEC": date(2026, 12, 28)}
    late = {"LATE": date(2026, 9, 18)}
    raised, seen, on = {}, {}, date(2026, 6, 1)
    while on <= date(2027, 5, 31):
        _upload(cid, on, unpaid, late)
        page = _page(cid, on)
        for it in page["act_on"]:
            if it["tier"] == 1:
                raised.setdefault(it["ref"], on)
        seen[on] = (_refs(page["act_on"]), _look(page))
        on += timedelta(days=7)

    # Listed when late, set aside once no file reaches them, and back 30 days ahead.
    assert seen[date(2026, 6, 29)][0] == ["NEVER", "LATE"]
    assert seen[date(2026, 9, 14)] == ([], ["NEVER", "LATE"])
    assert _item(cid, "LATE")["state"] == "closed_by_data"
    assert seen[date(2026, 9, 21)] == ([], ["NEVER"])
    assert raised == {"NEVER": date(2027, 4, 5), "DEC": date(2027, 4, 5)}   # Mondays only
    # Past it, they stay until the seller decides.
    assert sorted(seen[date(2027, 5, 31)][0]) == ["DEC", "NEVER"]
    assert seen[date(2027, 5, 31)][1] == []


def test_the_payment_that_closes_an_old_item_is_named_and_can_be_undone(cid):
    old = {"LATE": date(2026, 6, 12)}
    _upload(cid, date(2026, 6, 30), old)
    _upload(cid, date(2026, 7, 31), old)
    assert _item(cid, "LATE")["state"] == "out_of_window"
    out = _upload(cid, date(2026, 9, 21), old, {"LATE": date(2026, 9, 18)})
    item = _item(cid, "LATE")
    assert (out["closed"], item["state"]) == (1, "closed_by_data")
    last = operator_items.item_history(cid, item["id"])[-1]
    assert last["run_id"] == out["run_id"] and "已有所缺的单证或收汇" in last["note"]
    again = _upload(cid, date(2026, 9, 28), old, {"LATE": date(2026, 9, 18)})
    assert again["closed"] == 0                             # still in the file: said once
    assert operator_items.item_history(cid, item["id"])[-1] == last
    assert operator_items.undo_close(cid, item["id"])["state"] == "open"


def test_an_older_file_uploaded_late_does_not_overrule_a_newer_one(cid):
    """The newer 收汇 file covers that payment date and does not have it."""
    old = {"LATE": date(2026, 6, 12)}
    _upload(cid, date(2026, 7, 10), old)
    out = _upload(cid, date(2026, 7, 8), old, {"LATE": date(2026, 6, 25)}, span=20)
    assert out["closed"] == 0 and _item(cid, "LATE")["state"] == "open"


def test_a_receipt_that_is_not_settled_closes_nothing(cid):
    old = {"LATE": date(2026, 6, 12)}
    _upload(cid, date(2026, 6, 30), old)
    _upload(cid, date(2026, 7, 31), old)
    on = date(2026, 9, 21)
    records = {"exports": [_export("NEW", on)], "input_invoices": [],
               "receipts": [_receipt("LATE", on, settled=0), _receipt("X", on)]}
    _save(cid, "rebate", rebate_engine.check_records(records), on)
    assert _item(cid, "LATE")["state"] == "out_of_window"


def test_another_problem_of_the_same_order_is_not_closed_by_its_payment(cid):
    """退税率缺失 is about the export, so a receipt does not solve it."""
    day = date(2026, 6, 12)
    first = {"exports": [dict(_export("LATE", day, customs="LATE"), 退税率="")],
             "receipts": [_receipt("X", date(2026, 6, 30))], "input_invoices": []}
    first["exports"].append(_export("END", date(2026, 6, 30)))
    first["receipts"].append(_receipt("Y", day))
    _save(cid, "rebate", rebate_engine.check_records(first), date(2026, 6, 30))
    _upload(cid, date(2026, 9, 21), {}, {"LATE": date(2026, 9, 18)})
    assert _item(cid, "LATE")["state"] == "closed_by_data"
    rate = _item(cid, "LATE", "退税率缺失(用默认)")
    assert (rate["state"], rate["deadline"]) == ("out_of_window", None)


def test_a_payment_closes_an_export_that_was_left_waiting(cid):
    """Never listed by an upload itself: its files moved past it while it was waiting."""
    old = {"SLOW": date(2026, 6, 28)}
    _upload(cid, date(2026, 6, 30), old)
    assert _item(cid, "SLOW") is None                       # may still be on its way
    _upload(cid, date(2026, 8, 5), old)
    item = _item(cid, "SLOW")
    assert (item["state"], item["deadline"]) == ("out_of_window", "2027-04-30")
    _upload(cid, date(2026, 9, 21), old, {"SLOW": date(2026, 9, 18)})
    assert _item(cid, "SLOW")["state"] == "closed_by_data"


def _threeflow(cid, on, **names):
    """One 三流合一 upload of the 20 days up to `on`: one whole order at each end, and on the
    last day the papers `names` = {flow: [order refs]}."""
    flows = ("orders", "customs", "invoices", "receipts")
    records = {r: [] for r in flows}
    for refs, day in ((names, on), *((dict.fromkeys(flows, [f"W{d}"]), d)
                                     for d in (on - timedelta(days=20), on))):
        for flow, some in refs.items():
            records[flow] += [
                {"订单号": ref, **dict.fromkeys(("日期", "报关日期", "收款日期", "开票日期"),
                                             day.isoformat()),
                 **dict.fromkeys(("金额", "成交金额", "收款金额", "价税合计"), "100")}
                for ref in some]
    return _save(cid, "threeflow", threeflow_engine.check_records(records), on)


def test_a_threeflow_order_that_vanished_is_not_closed_by_its_payment(cid):
    """Its receipt came, but the order is gone from inside the orders file: still a problem."""
    _threeflow(cid, date(2026, 6, 10), orders=["ONE"], customs=["ONE"], invoices=["ONE"])
    _threeflow(cid, date(2026, 6, 15), receipts=["ONE"])
    assert _item(cid, "ONE", "缺流")["state"] == "open"


def test_papers_that_turn_up_later_close_a_threeflow_order_only_when_all_came(cid):
    def upload(on, **names):
        return _threeflow(cid, on, **names)

    upload(date(2026, 6, 10), orders=["ONE", "TWO"], customs=["ONE", "TWO"], invoices=["ONE"])
    assert {_item(cid, r, "缺流")["state"] for r in ("ONE", "TWO")} == {"open"}
    upload(date(2026, 8, 1))
    assert {_item(cid, r, "缺流")["state"] for r in ("ONE", "TWO")} == {"out_of_window"}
    upload(date(2026, 9, 1), receipts=["ONE", "TWO"])
    assert _item(cid, "ONE", "缺流")["state"] == "closed_by_data"
    assert _item(cid, "TWO", "缺流")["state"] == "out_of_window"     # its invoice is missing


# ---------------------------------------------------------------------------
# What must not lose a deadline
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("cause, without", [("退税率缺失(用默认)", "exports"),
                                            ("进项税额为0", "input_invoices")])
def test_nor_does_it_close_the_other_problems_of_that_file(cid, cause, without):
    day, end = date(2026, 6, 10), date(2026, 6, 30)
    files = {"exports": [dict(_export("BAD", day, customs="BAD"), 退税率=""), _export("E", end)],
             "receipts": [_receipt("BAD", day), _receipt("E", end)],
             "input_invoices": [{"发票号": "BAD", "税额": "0", "税率": "0.13", "开票日期": str(day)},
                                {"发票号": "I", "税额": "9", "税率": "0.13", "开票日期": str(end)}]}
    _save(cid, "rebate", rebate_engine.check_records(files), end)
    rest = {role: rows for role, rows in files.items() if role != without}
    _save(cid, "rebate", rebate_engine.check_records(rest), end)
    assert _item(cid, "BAD", cause)["state"] == "open"
    solved = dict(files, **{without: files[without][1:] + [
        dict(files[without][0], 退税率="0.13", 税额="9")]})
    _save(cid, "rebate", rebate_engine.check_records(solved), end)
    assert _item(cid, "BAD", cause)["state"] == "closed_by_data"


@pytest.mark.parametrize("without", ["receipts", "exports"])
def test_an_upload_without_a_file_that_shows_it_does_not_close_an_unpaid_export(cid, without):
    old = {"NEVER": date(2026, 6, 10)}
    _upload(cid, date(2026, 6, 24), old)
    out = _upload(cid, date(2026, 6, 25), old, **{without: False})
    assert out["closed"] == 0 and _item(cid, "NEVER")["state"] == "open"
    _upload(cid, date(2026, 6, 26), {}, {"NEVER": date(2026, 6, 25)},
            more_exports=[_export("NEVER", date(2026, 6, 10))])
    assert _item(cid, "NEVER")["state"] == "closed_by_data"         # and with it, it closes


def test_a_near_deadline_does_not_wait_for_the_usual_delay(cid):
    """Payments that take 100 days: an export of 30 December is not late on 5 April, but
    its deadline is 25 days away. On 1 March it still waits."""
    old = {"DEC": date(2026, 12, 30)}
    assert _upload(cid, date(2027, 3, 1), old, span=150, lag=100)["waiting"] >= 1
    assert _item(cid, "DEC") is None
    _upload(cid, date(2027, 4, 5), old, span=150, lag=100)
    assert _item(cid, "DEC")["state"] == "open"
    assert "DEC" in _refs(it for it in _page(cid, date(2027, 4, 5))["act_on"] if it["tier"] == 1)


def test_an_old_month_uploaded_after_its_deadline_raises_only_what_its_files_show(cid):
    """September 2025 uploaded in December 2026: its last exports were not late yet when the
    file was made. Once newer files are in, nothing in it says how April 2026 ended."""
    now, old = date(2026, 12, 22), {"OLD": date(2025, 9, 5)}
    result = _upload(cid, date(2025, 9, 30), old, now=now)
    assert result["waiting"] == 12 and _refs(_page(cid, now)["act_on"]) == ["OLD"]
    top = _page(cid, now)["act_on"][0]
    assert top["past_deadline"] and "36 个月" in top["deadline_note"]
    _upload(cid, now, {"CUR": date(2026, 12, 5)})
    page = _page(cid, now)
    assert _refs(page["act_on"]) == ["CUR"]
    look = page["needs_look"]["out_of_window"]
    assert "OLD" in _refs(look) and len(look) == 13
    assert {(it["deadline"], it["deadline_note"]) for it in look} == {("2026-04-30", "")}


def test_an_item_listed_on_the_last_day_is_still_raised(cid):
    _upload(cid, DUE, {"DEC": date(2026, 12, 30)}, span=130)
    _upload(cid, date(2027, 5, 31))
    assert _item(cid, "DEC")["state"] == "out_of_window"
    assert "DEC" in _refs(_page(cid, date(2027, 5, 31))["act_on"])


def test_an_item_from_before_deadlines_were_recorded_still_gets_one(cid):
    _upload(cid, date(2026, 6, 24), {"NEVER": date(2026, 6, 10)})
    with db.session_scope() as s:
        s.query(OperatorItem).update({OperatorItem.deadline: None})
    assert _item(cid, "NEVER")["deadline"] == "2027-04-30"
    assert _page(cid, date(2027, 4, 1))["act_on"][0]["ref"] == "NEVER"


def test_the_lead_time_is_30_days_and_can_be_changed(cid, monkeypatch):
    _upload(cid, date(2026, 6, 24), {"NEVER": date(2026, 6, 10)})
    _upload(cid, date(2026, 7, 24))
    assert _look(_page(cid, date(2027, 3, 30))) == ["NEVER"]
    page = _page(cid, date(2027, 3, 31))
    assert (_refs(page["act_on"]), _look(page)) == (["NEVER"], [])
    monkeypatch.setenv("OPERATOR_TAX_DEADLINE_DAYS", "10")
    assert _look(_page(cid, date(2027, 4, 19))) == ["NEVER"]
    assert _refs(_page(cid, date(2027, 4, 20))["act_on"]) == ["NEVER"]


def test_a_snooze_close_to_the_deadline_holds_but_never_past_it(cid):
    _upload(cid, date(2026, 6, 24), {"NEVER": date(2026, 6, 10)})
    item_id = _item(cid, "NEVER")["id"]

    def snooze(on, days):
        until = operator_items.snooze(cid, item_id, days, today=on)["snooze_until"]
        assert _refs(_page(cid, on)["act_on"]) == []        # the click is respected
        return until

    apr = lambda n: date(2027, 4, n)  # noqa: E731
    assert snooze(apr(1), 7) == "2027-04-08"                # raised, more than a week left
    assert _refs(_page(cid, apr(8))["act_on"]) == ["NEVER"]
    assert snooze(apr(24), 3) == "2027-04-27"
    assert _refs(_page(cid, apr(27))["act_on"]) == ["NEVER"]
    assert snooze(apr(27), 7) == "2027-04-29"               # the day before at the latest
    assert _refs(_page(cid, apr(29))["act_on"]) == ["NEVER"]
    assert snooze(apr(29), 3) == "2027-04-30"
    assert _refs(_page(cid, apr(30))["act_on"]) == ["NEVER"]
    assert snooze(apr(30), 3) == "2027-05-03"
    assert _refs(_page(cid, date(2027, 5, 3))["act_on"]) == ["NEVER"]


def test_a_decided_item_is_not_raised_again(cid):
    _upload(cid, date(2026, 6, 24), {"NEVER": date(2026, 6, 10)})
    assert operator_today.act(cid, _item(cid, "NEVER")["id"], "checked")
    assert _page(cid, date(2027, 4, 20))["act_on"] == []


# ---------------------------------------------------------------------------
# What the page and the 晨报 say
# ---------------------------------------------------------------------------
def test_the_page_says_what_the_deadline_is_and_means(cid):
    _upload(cid, date(2026, 6, 24), {"NEVER": date(2026, 6, 10)})
    far = _page(cid, date(2026, 6, 24))["act_on"][0]
    assert (far["deadline_label"], far["deadline_note"], far["tier"]) == ("收汇截止", "", 2)
    near = _page(cid, date(2027, 4, 1))["act_on"][0]
    assert near["tier"] == 1 and not near["past_deadline"]
    assert "已退的税款要缴回" in near["deadline_note"] and "视同收汇" in near["deadline_note"]
    assert _page(cid, DUE)["act_on"][0]["past_deadline"] is False
    late = _page(cid, date(2027, 5, 1))["act_on"][0]
    assert late["past_deadline"] and "36 个月" in late["deadline_note"]


def test_the_digest_names_the_deadline_once_and_counts_every_raised_item(cid):
    unpaid = {f"N{i}": date(2026, 6, 3 + i) for i in range(7)}
    _upload(cid, date(2026, 6, 24), unpaid)
    _upload(cid, date(2026, 7, 24))
    page = _page(cid, date(2027, 4, 1))
    assert len(page["act_on"]) == 5 and _look(page) == []
    text = operator_digest.compose(page, company_name="Acme", url="http://x")["text"]
    assert text.count("收汇截止 2027-04-30") == 5 and text.count("退税收汇：") == 1
    assert "【其他待处理】\n退税 2 项" in text
    late = operator_digest.compose(_page(cid, date(2027, 5, 1)), url="http://x")["text"]
    assert "已过截止日（2027-04-30）" in late


def test_other_sources_keep_their_own_deadline_words_and_lead_time(cid):
    crunch = {"crunch": {"week": 3, "date": "2026-07-20", "shortfall": 8000},
              "summary": {"as_of": "2026-07-01"}}
    run_id = metrics_store.create_run(cid, "cash", kind=RUN_KIND_RECON)
    operator_items.ingest_run(cid, run_id, "cash", crunch, now=_at(date(2026, 7, 1)))
    early = _page(cid, date(2026, 7, 12))["act_on"][0]
    assert (early["tier"], early["deadline_label"], early["deadline_note"]) == (2, "截止", "")
    near = _page(cid, date(2026, 7, 13))["act_on"][0]
    assert (near["tier"], near["deadline_note"]) == (1, "")
