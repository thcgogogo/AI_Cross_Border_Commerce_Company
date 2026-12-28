"""
sales_totals.py — how much an account sells, by month, for the owner of the site
(使用记录, docs/usage-records.md).

Nothing new is asked of the seller: the totals are added up from what their own files already
put into the database, only while they are recorded (usage.is_on), and replaced as a whole each
time. There are four kinds of files, and each knows other sales (`sources` in usage.yaml):

    reconciliation   settlement files that were reconciled, in ¥ at the rate of the platform pack
    creator_orders   TikTok Shop orders through creators
    ads              Amazon sales credited to ads
    traffic          Amazon sales over the period the seller typed in, which stays as it is

One order can be in several, so they are never added up. A figure that a file does not hold for
every one of its lines is unknown (None), never zero and never a part of the whole. No order,
product or buyer is stored here, only sums.
"""
import json
from calendar import monthrange
from collections import defaultdict
from datetime import date
from decimal import Decimal

from . import acq_imports, acq_tiktok_engine, usage
from .acq_imports import AMAZON, TIKTOK
from .db import session_scope
from .models import (ACQ_SOURCE_ADS, AcqCreatorOrder, AcqSearchTerm, AcqTraffic, SalesTotal,
                     SettlementReport)

RECONCILIATION, CREATOR_ORDERS, ADS, TRAFFIC = "reconciliation", "creator_orders", "ads", "traffic"
_CENT = Decimal("0.01")


def _first(day):
    return day.replace(day=1)


def _sum(values):
    """The sum, or None when one value is missing: a part is not the whole."""
    values = list(values)
    return None if any(v is None for v in values) else sum(values, Decimal(0))


def _total(source, platform, currency, days, month=None, **figures):
    return dict(source=source, platform=platform, currency=currency, month=month,
                date_from=min(days), date_to=max(days), **figures)


# ---------------------------------------------------------------------------
# One kind of files each: rows out of the database in, totals out. Pure.
# ---------------------------------------------------------------------------
def creator_orders(lines, statuses):
    """`lines` are the order lines of the affiliate export, one per order and SKU. An order that
    was cancelled before delivery was no sale."""
    months = defaultdict(list)
    for r in lines:
        if r.ordered_on is None or acq_tiktok_engine.standing(
                (r.settlement_status or "").lower(), r.refunded_quantity,
                statuses) == acq_tiktok_engine.CANCELLED:
            continue
        months[r.platform, r.currency, _first(r.ordered_on)].append(r)
    return [_total(CREATOR_ORDERS, platform, currency, [r.ordered_on for r in of], month,
                   sales=_sum(r.price if r.price is None else r.price * r.quantity for r in of),
                   refunds=_sum(r.price if r.price is None else r.price * r.refunded_quantity
                                for r in of),
                   orders=len({r.order_id for r in of}), units=sum(r.quantity for r in of))
            for (platform, currency, month), of in months.items() if currency]


def ads(rows):
    """`rows` are the days of the search term report. It names no refunds."""
    months = defaultdict(list)
    for r in rows:
        months[r.platform, r.currency, _first(r.date_from)].append(r)
    return [_total(ADS, platform, currency, [r.date_from for r in of], month,
                   sales=_sum(r.sales for r in of), orders=_whole(r.orders for r in of),
                   units=None, refunds=None)
            for (platform, currency, month), of in months.items() if currency]


def _whole(values):
    total = _sum(values)
    return None if total is None else int(total)


def traffic(rows):
    """`rows` are the products of the traffic reports. The report holds one total for a period,
    so it belongs to a month only when it covers exactly that month."""
    periods = defaultdict(list)
    for r in rows:
        periods[r.platform, r.currency, r.date_from, r.date_to].append(r)
    out = []
    for (platform, currency, start, end), of in periods.items():
        whole = (start.day == 1 and (start.year, start.month) == (end.year, end.month)
                 and end.day == monthrange(end.year, end.month)[1])
        if currency:
            out.append(_total(TRAFFIC, platform, currency, (start, end), start if whole else None,
                              sales=_sum(r.sales for r in of), units=_whole(r.units for r in of),
                              orders=None, refunds=None))
    return out


def _day(text):
    try:
        return date.fromisoformat(text or "")
    except ValueError:
        return None


def reconciliation(reports):
    """`reports` are (platform, result of the engine), the oldest first. Files overlap, so an
    order counts once, as the newest result has it. A result from before 使用记录 leaves out the
    refunded orders without saying so: its months have no refunds, and their sales are too low
    by those orders, which the owner page says."""
    out = []
    for platform in dict.fromkeys(p for p, _ in reports):
        orders, refunds, whole = {}, {}, {}
        blind = set()                               # months of results that hold no refunds
        for result in (r for p, r in reports if p == platform):
            given = [(o, _day(o.get("date"))) for o in result.get("orders") or []]
            for o, day in given:
                if day and o.get("ref") and o.get("amount"):
                    orders[o["ref"]] = (day, Decimal(str(o["amount"])))
            if "refunds" not in result:
                blind |= {_first(day) for _o, day in given if day}
                continue
            back = defaultdict(Decimal)
            for r in result["refunds"]:
                day = _day(r.get("date"))
                if not day:
                    continue
                back[r.get("ref") or "", day] += Decimal(str(r.get("refund") or 0))
                if r.get("ref") and r.get("amount"):
                    whole[r["ref"]] = (day, Decimal(str(r["amount"])))
            refunds.update(back)
        # A refund row that names what its order was worth stands for it when nothing else does.
        sold = {**whole, **orders}
        months = defaultdict(lambda: ([], []))
        for day, amount in sold.values():
            months[_first(day)][0].append((day, amount))
        for (_ref, day), amount in refunds.items():
            months[_first(day)][1].append((day, amount))
        out += [_total(RECONCILIATION, platform or "generic", "CNY",
                       [day for day, _ in sales + back], month,
                       # Only refunds, of orders that are in no file: what was sold is unknown.
                       sales=sum(a for _, a in sales) if sales else None,
                       orders=len(sales) or None,
                       refunds=None if month in blind else sum((a for _, a in back), Decimal(0)),
                       units=None)
                for month, (sales, back) in months.items()]
    return out


# ---------------------------------------------------------------------------
# Working them out again
# ---------------------------------------------------------------------------
def totals(session, company_id):
    """Every total of one account, from the files it has uploaded."""
    of = lambda table: session.query(table).filter_by(company_id=company_id)
    reports = [(r.platform, json.loads(r.summary_json)) for r in
               of(SettlementReport).order_by(SettlementReport.id) if r.summary_json]
    return [*reconciliation(reports),
            *creator_orders(of(AcqCreatorOrder).filter_by(platform=TIKTOK),
                            acq_imports.orders_pack()["statuses"]),
            *ads(of(AcqSearchTerm).filter_by(platform=AMAZON, source=ACQ_SOURCE_ADS)),
            *traffic(of(AcqTraffic).filter_by(platform=AMAZON))]


@usage.quietly
def refresh(company_id):
    """Replace an account's totals. None are kept while it is not recorded."""
    with session_scope() as session:
        rows = totals(session, company_id) if usage.recorded(session, company_id) else []
        session.query(SalesTotal).filter_by(company_id=company_id).delete()
        for row in rows:
            if row["date_to"] >= usage.oldest_day():
                session.add(SalesTotal(company_id=company_id, **{
                    **row, "sales": _cents(row["sales"]), "refunds": _cents(row["refunds"])}))
    return len(rows)


def _cents(amount):
    return None if amount is None else amount.quantize(_CENT)
