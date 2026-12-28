"""
test_sales_totals.py — 使用记录 (docs/usage-records.md): the monthly sales of an account.

  - Each kind of file gives its own totals, by month, platform and currency; none are mixed.
  - Cancelled orders are no sales, an order in two files counts once, and a figure that one line
    lacks is unknown for the whole month instead of too small.
  - Results from before the feature say that their refunds are unknown.
  - Uploads, deletions, a reconciliation, the switch and the night each bring them up to date.
  - No product, order or creator is in the table.

Network-free, no real model. Run from the project root:

    .venv/bin/python -m pytest tests/test_sales_totals.py -v
"""
import os
import sys
from datetime import date
from decimal import Decimal
from types import SimpleNamespace as Row

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import (acq_imports, db, metrics_store, sales_totals, settlement_orchestrator,  # noqa: E402
                        usage, workflow_chassis)
from agent_team.memory import SharedMemory  # noqa: E402
from agent_team.models import RUN_KIND_RECON, SalesTotal  # noqa: E402
from tests import test_acquisition_ads as ads  # noqa: E402
from tests import test_acquisition_creators as creators  # noqa: E402
from tests import test_acquisition_traffic as traffic  # noqa: E402
from tests import test_settlement_recon as recon  # noqa: E402
from tests.test_usage_records import seller, sign_up, site, switch  # noqa: E402, F401

STATUSES = acq_imports.orders_pack()["statuses"]
JUNE, JULY = date(2026, 6, 1), date(2026, 7, 1)


def _line(order, day, price="10", quantity=1, back=0, status="Settled", currency="USD"):
    return Row(platform="tiktok", order_id=order, ordered_on=day, currency=currency,
               price=None if price is None else Decimal(price), quantity=quantity,
               refunded_quantity=back, settlement_status=status)


def _figures(rows, *fields):
    return [tuple(r[f] for f in fields) for r in rows]


# ---- one kind of files each --------------------------------------------------------------------
def test_creator_orders_by_month_and_currency():
    rows = sales_totals.creator_orders([
        _line("1", date(2026, 6, 3), quantity=2), _line("1", date(2026, 6, 3), "5"),
        _line("2", date(2026, 6, 28), back=1), _line("3", date(2026, 7, 1)),
        _line("4", date(2026, 7, 2), currency="GBP"), _line("5", None)], STATUSES)
    assert _figures(rows, "month", "currency", "sales", "orders", "units", "refunds") == [
        (JUNE, "USD", 35, 2, 4, 10), (JULY, "USD", 10, 1, 1, 0), (JULY, "GBP", 10, 1, 1, 0)]
    assert (rows[0]["date_from"], rows[0]["date_to"]) == (date(2026, 6, 3), date(2026, 6, 28))


def test_a_cancelled_order_is_no_sale_and_a_refunded_one_is():
    rows = sales_totals.creator_orders([
        _line("1", JUNE), _line("2", JUNE, status="Cancelled"), _line("3", JUNE, status="INELIGIBLE"),
        _line("4", JUNE, status="Ineligible", back=1), _line("5", JUNE, status="a new word")],
        STATUSES)
    assert _figures(rows, "sales", "orders", "refunds") == [(30, 3, 10)]


def test_one_missing_figure_makes_the_month_unknown():
    (row,) = sales_totals.creator_orders([_line("1", JUNE), _line("2", JUNE, None)], STATUSES)
    assert row["sales"] is None and row["refunds"] is None and row["orders"] == 2


def test_ad_sales_have_no_refunds():
    day = lambda d, sales, orders: Row(platform="amazon", currency="USD", date_from=d, sales=sales,
                                       orders=orders)
    rows = sales_totals.ads([day(JUNE, Decimal(25), 1), day(date(2026, 6, 9), Decimal(50), 2),
                             day(JULY, None, 1)])
    assert _figures(rows, "month", "sales", "orders", "units", "refunds") == [
        (JUNE, 75, 3, None, None), (JULY, None, 1, None, None)]


def test_a_traffic_report_stays_the_period_it_covers():
    product = lambda start, end: Row(platform="amazon", currency="USD", date_from=start, date_to=end,
                                     units=3, sales=Decimal(75))
    june, weeks = (JUNE, date(2026, 6, 30)), (date(2026, 6, 15), date(2026, 7, 12))
    rows = sales_totals.traffic([product(*june), product(*june), product(*weeks)])
    assert _figures(rows, "month", "date_from", "date_to", "units", "sales", "orders") == [
        (JUNE, *june, 6, 150, None), (None, *weeks, 3, 75, None)]


# ---- reconciliation ------------------------------------------------------------------------------
def _order(ref, amount, day="2026-06-05"):
    return {"ref": ref, "amount": amount, "net": amount, "date": day}


def _refund(ref, refund, day="2026-06-20", amount=0):
    return {"ref": ref, "amount": amount, "refund": refund, "date": day}


def test_an_order_in_two_files_counts_once_as_the_newest_has_it():
    rows = sales_totals.reconciliation([
        ("amazon", {"orders": [_order("A", 100), _order("B", 50)], "refunds": []}),
        ("amazon", {"orders": [_order("B", 60), _order("C", 5, "2026-07-01")],
                    "refunds": [_refund("A", 30)]})])
    assert _figures(rows, "month", "sales", "orders", "refunds", "currency") == [
        (JUNE, 160, 2, 30, "CNY"), (JULY, 5, 1, 0, "CNY")]


def test_the_same_refund_in_two_files_counts_once_and_two_on_one_day_both():
    rows = sales_totals.reconciliation([
        ("generic", {"orders": [_order("A", 100)], "refunds": [_refund("A", 10), _refund("A", 5)]}),
        ("generic", {"orders": [], "refunds": [_refund("A", 10), _refund("A", 5)]})])
    assert _figures(rows, "refunds") == [(15,)]


def test_a_refunded_order_that_is_nowhere_else_still_was_a_sale():
    rows = sales_totals.reconciliation([
        ("generic", {"orders": [_order("A", 100)], "refunds": [_refund("B", 40, amount=40)]})])
    assert _figures(rows, "sales", "orders", "refunds") == [(140, 2, 40)]


def test_a_result_from_before_leaves_refunds_unknown():
    rows = sales_totals.reconciliation([("amazon", {"orders": [_order("A", 100)]})])
    assert _figures(rows, "sales", "refunds") == [(100, None)]


def test_a_month_of_refunds_only_has_unknown_sales():
    rows = sales_totals.reconciliation([("amazon", {"orders": [], "refunds": [_refund("A", 9)]})])
    assert _figures(rows, "sales", "orders", "refunds") == [(None, None, 9)]


def test_platforms_are_not_mixed():
    rows = sales_totals.reconciliation([
        ("amazon", {"orders": [_order("A", 1)], "refunds": []}),
        (None, {"orders": [_order("A", 2, ""), _order("A", 2)], "refunds": []})])
    assert _figures(rows, "platform", "sales") == [("amazon", 1), ("generic", 2)]


# ---- kept up to date -----------------------------------------------------------------------------
def _kept(**of):
    with db.session_scope() as s:
        rows = s.query(SalesTotal).filter_by(**of).order_by(SalesTotal.date_from).all()
        s.expunge_all()
        return rows


def test_uploads_and_deletions_change_the_totals(seller):
    assert not _kept()
    ads._ads(seller, ads._line("yoga mat", 40, 3))
    sold = _kept(source="ads")
    assert sum(r.orders for r in sold) == 3 and sum(r.sales for r in sold) == 75
    creators._send(seller, [creators._order("jane"), creators._order("jane", currency="GBP")])
    assert sorted((r.currency, r.sales, r.orders) for r in _kept(source="creator_orders")) == [
        ("GBP", 25, 1), ("USD", 25, 1)]
    traffic._upload(seller, ("r.csv", traffic._csv(traffic.TRAFFIC, [traffic._row(900, 60)])))
    assert [(r.units, r.sales) for r in _kept(source="traffic")] == [(60, 1500)]
    assert seller.delete("/api/acquisition/ads").status_code == 200
    assert not _kept(source="ads") and _kept(source="traffic")


def test_the_switch_takes_them_away_and_brings_them_back(seller):
    ads._ads(seller, ads._line("yoga mat", 40, 3))
    switch(seller, False)
    assert not _kept()
    ads._ads(seller, ads._line("cheap mat", 40, 1))
    assert not _kept()
    switch(seller, True)
    assert sum(r.orders for r in _kept(source="ads")) == 4


def test_nothing_is_kept_for_an_account_that_was_not_asked(site):
    client = sign_up("a@example.com", None)
    ads._ads(client, ads._line("yoga mat", 40, 3))
    app._run_usage_nightly()
    assert not _kept()


def test_a_reconciliation_adds_its_months(seller, tmp_path, monkeypatch):
    monkeypatch.setenv("USAGE_KEEP_DAYS", "3650")
    monkeypatch.setattr(workflow_chassis, "render_workflow_pdf", lambda *a, **k: None)
    sent_back = {**recon._PLAT_CLEAN[0], "交易号": "WX3", "状态": "REFUND", "退款金额": "40.00"}
    files = {"platform": [*recon._PLAT_CLEAN, sent_back], "bank": recon._BANK_CLEAN,
             "ledger": recon._LEDGER_CLEAN}
    for role, rows in files.items():
        head = list(rows[-1])
        path = tmp_path / f"{role}.csv"
        path.write_bytes(recon._csv_bytes(head, [[r.get(c, "") for c in head] for r in rows]))
        files[role] = str(path)
    company = metrics_store.get_or_create_company("a@example.com")
    settlement_orchestrator.SettlementOrchestrator(
        SharedMemory("job1", store_dir=str(tmp_path / "m")), files, platform_key="generic",
        company_id=company, facts_only=True,
        run_id=metrics_store.create_run(company, "对账", kind=RUN_KIND_RECON)).run()
    (row,) = _kept(source="reconciliation")
    assert (row.month, row.sales, row.orders, row.currency) == (JUNE, 300, 2, "CNY")
    assert row.refunds == 40


def test_the_night_brings_every_account_up_to_date(seller, monkeypatch):
    ads._ads(seller, ads._line("yoga mat", 40, 3))
    with db.session_scope() as s:
        s.query(SalesTotal).delete()
    app._run_usage_nightly()
    assert _kept(source="ads")
    assert usage.asked() == [metrics_store.get_or_create_company("a@example.com")]


def test_months_older_than_the_records_are_not_kept(seller, monkeypatch):
    ads._ads(seller, ads._line("yoga mat", 40, 3))
    assert _kept()
    monkeypatch.setenv("USAGE_KEEP_DAYS", "1")
    app._run_usage_nightly()
    assert all(r.date_to >= usage.oldest_day() for r in _kept())
