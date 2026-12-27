"""
test_real_export_headers.py — column names and words seen in public copies of real exports.

  - Amazon's new ad report: "Date range" instead of a day, ="123" cells, one line split in two.
  - Amazon's traffic report with long dashes ("Sessions – Total").
  - TikTok's US wording "Not eligible".

The headers are Amazon's and TikTok's; every value here is made up. Network-free, no model.

    .venv/bin/python -m pytest tests/test_real_export_headers.py -v
"""
import csv
import io
import os
import sys
from datetime import timedelta

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import acq_imports, acq_tiktok_engine, db, operator_items  # noqa: E402
from agent_team.acq_costs import ProductError  # noqa: E402
from agent_team.customers import CustomerStore  # noqa: E402

END = operator_items.business_today() - timedelta(days=1)
SETTLED = END - timedelta(days=7)
# The new search term report, in its own order.
TERMS = ["Budget currency", "Date range", "Advertiser account ID", "Advertiser account name",
         "Portfolio ID", "Portfolio name", "Campaign ID", "Campaign name", "Ad group ID",
         "Ad group name", "Search term", "Impressions", "Clicks", "CTR", "Total cost", "Purchases",
         "Sales", "Units sold", "Cost per purchase", "Purchase rate", "ROAS",
         "Purchases (promoted)", "Sales (promoted)", "Purchases (halo)", "Sales (halo)",
         "Purchases (new to brand)", "Sales (new to brand)", "Detail page views"]
PRODUCTS = ["Date range", "Campaign name", "Ad group name", "Advertised product ID",
            "Advertised product SKU", "Clicks"]
TRAFFIC = ["(Parent) ASIN", "(Child) ASIN", "Title", "SKU", "Sessions – Total",
           "Sessions – Total – B2B", "Session percentage – Total",
           "Session percentage – Total – B2B", "Page views – Total", "Page views – Total – B2B",
           "Page views percentage – Total", "Page views percentage – Total – B2B",
           "Featured Offer (Buy Box) percentage", "Featured Offer (Buy Box) percentage – B2B",
           "Units ordered", "Units ordered – B2B", "Unit Session Percentage",
           "Unit session percentage – B2B", "Ordered Product Sales",
           "Ordered product sales – B2B", "Total order items", "Total order items – B2B"]


def _csv(header, *rows):
    out = io.StringIO()
    csv.writer(out).writerows([header, *rows])
    return out.getvalue().encode("utf-8-sig")


def _day(day):
    return day.strftime("%b %d, %Y")


def _term(dates, term="yoga mat", clicks=40, cost="32.00", orders=0, **change):
    line = {"Budget currency": "USD", "Date range": dates, "Campaign ID": '="170574860392093"',
            "Campaign name": "C1", "Ad group name": "G1", "Search term": term,
            "Impressions": clicks * 9, "Clicks": clicks, "Total cost": cost, "Purchases": orders,
            "Sales": "0.00", "Purchases (halo)": 0, "Sales (halo)": "0.00", **change}
    return [line.get(name, "") for name in TERMS]


def _one_day(day):
    return f"{_day(day)} - {_day(day)}"


def _read(header, *rows):
    return acq_imports.read_report(_csv(header, *rows), "report.csv")


# ---- the new ad reports ---------------------------------------------------------
@pytest.mark.parametrize("dates", [
    f"{_day(SETTLED)} - {_day(END)}", f"{SETTLED} - {END}", f"{_day(SETTLED)} – {_day(END)}",
    "Jan 2026 - May 2026", "May 2026"],
    ids=["range-in-words", "range-in-digits", "range-with-a-long-dash", "months", "one-month"])
def test_a_term_report_without_days_says_how_to_get_them(dates):
    with pytest.raises(ProductError) as e:
        _read(TERMS, _term(_one_day(SETTLED)), _term(dates, "mat"))
    assert len(e.value.messages) == 1                       # said once, not once per line
    assert "Date range" in e.value.messages[0] and "「Date」" in e.value.messages[0]


@pytest.mark.parametrize("write", [_one_day, _day, str])
def test_a_range_of_one_day_is_that_day(write):
    report = _read(TERMS, _term(write(SETTLED)), _term(write(END), clicks=1, cost="0.80"))
    assert (report["date_from"], report["date_to"]) == (SETTLED, END)
    assert {r["currency"] for r in report["rows"].values()} == {"USD"}


def test_the_date_column_wins_over_the_range():
    report = _read(["Date", *TERMS], [str(SETTLED), *_term(f"{_day(SETTLED)} - {_day(END)}")])
    assert (report["date_from"], report["date_to"]) == (SETTLED, SETTLED)


@pytest.mark.parametrize("dates, message", [("", "日期是空的"), ("last week", "日期看不懂")])
def test_a_range_that_cannot_be_read_is_refused(dates, message):
    with pytest.raises(ProductError) as e:
        _read(TERMS, _term(dates))
    assert message in "".join(e.value.messages)


def test_a_click_and_its_order_on_two_lines_are_added_together():
    day = _one_day(SETTLED)
    [row] = _read(TERMS, _term(day), _term(day, clicks=0, cost="0.00", orders=1))["rows"].values()
    assert (row["clicks"], row["orders"], float(row["spend"])) == (40, 1, 32.0)


def test_products_may_cover_many_days_and_excel_cells_are_unwrapped():
    [row] = _read(PRODUCTS, [f"{_day(SETTLED)} - {_day(END)}", "C1", "G1", '="B0ABCD1234"',
                             '="001"', 40])["rows"].values()
    assert (row["date_from"], row["date_to"]) == (SETTLED, END)
    assert (row["product_id"], row["term"]) == ("B0ABCD1234", "001")


def test_months_are_not_guessed_for_products():
    with pytest.raises(ProductError):
        _read(PRODUCTS, ["Jan 2026 - May 2026", "C1", "G1", "B0ABCD1234", "", 40])


def test_the_new_reports_give_a_verdict(tmp_path, monkeypatch):
    db.init_db(str(tmp_path / "brain.db"))
    monkeypatch.setattr(app, "CUSTOMERS", CustomerStore())
    client = app.app.test_client()
    assert client.post("/api/signup", json={
        "name": "a", "email": "a@example.com", "password": "password1"}).status_code == 200
    assert client.post("/api/acquisition/products", json={
        "platform": "amazon", "product_id": "B0ABCD1234", "name": "瑜伽垫", "currency": "USD",
        "price": "25", "product_cost": "6", "shipping_cost": "4.25", "fee_pct": "15",
        "keep_profit": "5"}).status_code == 200
    days = [[str(d), *_term("")] for d in (SETTLED, END)]
    r = client.post("/api/acquisition/ads", data={"files": [
        (io.BytesIO(_csv(["Date", *TERMS], *days)), "terms.csv"),
        (io.BytesIO(_csv(PRODUCTS, [f"{_day(SETTLED)} - {_day(END)}", "C1", "G1", "B0ABCD1234",
                                    "", 80])), "products.csv")]})
    assert r.status_code == 200, r.get_json()
    [term] = client.get("/api/acquisition/ads").get_json()["terms"]
    assert (term["term"], term["verdict"], term["clicks"]) == ("yoga mat", "stop", 40)


# ---- long dashes ----------------------------------------------------------------
@pytest.mark.parametrize("dash", "-‐‑‒–—−")
def test_a_traffic_report_with_any_dash_is_read(dash):
    line = ["B0PARENT01", "B0ABCD1234", "Yoga mat", "", "1,200", "7", "9%", "1%", "2,400", "9",
            "9%", "1%", "98.50%", "50%", "84", "2", "7.00%", "1%", "$2,100.00", "$50", "80", "2"]
    report = acq_imports.read_period_report(
        _csv([name.replace("–", dash) for name in TRAFFIC], line), "BusinessReport.csv",
        (END - timedelta(days=27), END), "")
    [row] = report["rows"].values()
    assert (row["sessions"], row["units"]) == (1200, 84)    # the total, not its B2B twin


# ---- TikTok's US wording --------------------------------------------------------
@pytest.mark.parametrize("word", ["Ineligible", "Not eligible", "Not Eligible"])
def test_not_eligible_counts_as_failed_not_as_waiting(word):
    statuses = acq_imports.orders_pack()["statuses"]
    assert word.lower() in statuses["failed"]
    assert acq_tiktok_engine.standing(word.lower(), 1, statuses) == acq_tiktok_engine.SETTLED
    assert acq_tiktok_engine.standing(word.lower(), 0, statuses) == acq_tiktok_engine.CANCELLED
