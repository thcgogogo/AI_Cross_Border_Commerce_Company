"""
test_acquisition_traffic.py — AI 获客 step 3: 流失诊断 and 效果追踪.

  - The worked example of the design doc gives the same split here.
  - A simulated shop with planted problems: how many are found, how many false alarms.
  - The checks run in order: stock, buy button, enough data, then visits or conversion; the
    search query report splits the last two further.
  - Reports: English and Chinese column names; all or nothing; the seller's dates are checked
    against everything the file does say.
  - 本周行动 holds both kinds of suggestion; an answer counts until the reports can say
    something new; 效果追踪 says what followed.
  - Every row belongs to one company.

Network-free, no model. Run from the project root:

    .venv/bin/python -m pytest tests/test_acquisition_traffic.py -v
"""
import csv
import io
import os
import random
import sys
from datetime import timedelta
from decimal import Decimal as D

import pytest
from openpyxl import Workbook

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import acq_actions, acq_costs, acq_imports, db, operator_items  # noqa: E402
from agent_team import acq_amazon_engine as ads_engine  # noqa: E402
from agent_team import acq_traffic_engine as engine  # noqa: E402
from agent_team.customers import CustomerStore  # noqa: E402
from agent_team.models import AcqAction, AcqSearchTerm, AcqTraffic  # noqa: E402

RULES = acq_imports.traffic_pack()["rules"]
ADS_RULES = acq_imports.ads_pack()["rules"]
TODAY = operator_items.business_today()
NOW, WAS = engine.wanted([], TODAY, RULES)          # the two periods the page asks for
ASIN = "B0ABCD1234"
# $25 price, $14 of other costs: each order earns $11 before ads.
PRODUCT = {"platform": "amazon", "product_id": ASIN, "name": "瑜伽垫", "currency": "USD",
           "price": "25", "product_cost": "6", "shipping_cost": "4.25", "fee_pct": "15",
           "keep_profit": "5", "stock": "50"}
TRAFFIC = ["(Parent) ASIN", "(Child) ASIN", "Title", "Sessions - Mobile App",
           "Sessions - Browser", "Sessions - Total", "Sessions - Total - B2B",
           "Page Views - Total", "Featured Offer (Buy Box) Percentage", "Units Ordered",
           "Units Ordered - B2B", "Unit Session Percentage", "Ordered Product Sales"]
QUERIES = ["Search Query", "Search Query Score", "Search Query Volume",
           "Impressions: Total Count", "Impressions: ASIN Count", "Impressions: ASIN Share %",
           "Clicks: Total Count", "Clicks: Click Rate %", "Clicks: ASIN Count",
           "Purchases: Total Count", "Purchases: ASIN Count", "Reporting Date"]


@pytest.fixture
def client(tmp_path, monkeypatch):
    db.init_db(str(tmp_path / "brain.db"))
    monkeypatch.setattr(app, "CUSTOMERS", CustomerStore())
    monkeypatch.setenv("SIGNUP_ALLOWED_EMAILS", "b@example.com")
    client = _client("a@example.com")
    _product(client)
    return client


def _client(email):
    client = app.app.test_client()
    r = client.post("/api/signup", json={"name": "a", "email": email, "password": "password1"})
    assert r.status_code == 200, r.get_json()
    return client


def _product(client, asin=ASIN, **change):
    r = client.post("/api/acquisition/products", json={**PRODUCT, "product_id": asin, **change})
    assert r.status_code == 200, r.get_json()
    return r.get_json()["product"]["id"]


def _csv(header, rows, first=None, encoding="utf-8"):
    out = io.StringIO()
    csv.writer(out).writerows([*([first] if first else []), header, *rows])
    return out.getvalue().encode(encoding)


def _row(sessions, units, *, asin=ASIN, held="98.50%", sign="$"):
    return ["B0PARENT01", asin, "Yoga mat, blue", "", "", f"{sessions:,}", "9",
            f"{sessions * 2:,}", held, f"{units:,}", "1", "7.00%", f"{sign}{units * 25:,.2f}"]


def _upload(client, *files, period=NOW, product_id="", status=200):
    r = client.post("/api/acquisition/traffic", data={
        "date_from": str(period[0]), "date_to": str(period[1]), "product_id": product_id,
        "files": [(io.BytesIO(raw), name) for name, raw in files]})
    assert r.status_code == status, r.get_json()
    return r.get_json()


def _traffic(client, *rows, period=NOW, **kw):
    return _upload(client, ("BusinessReport.csv", _csv(TRAFFIC, rows)), period=period, **kw)


def _query(term, impressions, clicks, orders, day=NOW[1]):
    """(everyone's, the product's own) for each stage."""
    return [term, 1, 900, impressions[0], impressions[1], "1%", clicks[0], "1%", clicks[1],
            orders[0], orders[1], day.isoformat()]


def _queries(client, *rows, period=NOW, first=("ASIN or Product=[\"B0ABCD1234\"]",), **kw):
    return _upload(client, ("sqp.csv", _csv(QUERIES, rows, first)), period=period, **kw)


def _page(client):
    r = client.get("/api/acquisition/traffic")
    assert r.status_code == 200
    return r.get_json()


def _found(client):
    return {p["product_id"]: p for p in _page(client)["products"]}


def _overview(client):
    return client.get("/api/acquisition").get_json()


def _answer(client, key, decision, status=200):
    r = client.post("/api/acquisition/actions", json={"keys": [key], "decision": decision})
    assert r.status_code == status, r.get_json()


def _on(monkeypatch, day):
    monkeypatch.setattr(operator_items, "business_today", lambda: day)


# ---- one product ------------------------------------------------------------------
def _figures(sessions, units, held="98", days=28, absent=False):
    return {"days": days, "sessions": sessions, "page_views": sessions * 2, "units": units,
            "buy_button_pct": None if held is None else D(held), "absent": absent}


def test_worked_example():
    """400 to 273 units: fewer visits explain about 8, lower conversion about 119."""
    out = engine.diagnose(_figures(3900, 273), _figures(4000, 400), 50, RULES)
    assert (out["diagnosis"], out["lost"]) == ("conversion", 127)
    assert out["why"] == "少卖约 127 件：转化下降约占 119 件，访客减少约占 8 件。"


@pytest.mark.parametrize("now, was, stock, diagnosis", [
    (_figures(3900, 273, "70"), _figures(4000, 400), 0, "no_stock"),
    (_figures(3900, 273, "70"), _figures(4000, 400), 5, "buy_button"),
    (_figures(3900, 273, "70"), None, 5, "buy_button"),          # needs nothing to compare
    (_figures(3900, 273), None, 5, "no_data"),
    (_figures(2000, 200), _figures(4000, 400), 5, "visits"),
    (_figures(4000, 200), _figures(4000, 400), None, "conversion"),
    (_figures(40, 2), _figures(40, 5), 5, "no_data"),            # chance explains 3 fewer
    (_figures(4000, 350), _figures(4000, 400), 5, "fine"),       # 12% fewer is not a fall
    (_figures(4000, 500), _figures(4000, 400), 5, "fine"),
    (_figures(5, 1, "80"), _figures(6, 1), 5, "fine"),           # 8 of 10 views says little
    (_figures(1000, 100, None, days=7), _figures(4000, 400), 5, "fine"),     # days line up
    (_figures(0, 0, None, absent=True), _figures(4000, 400), 5, "visits")])
def test_the_first_check_that_applies_is_the_diagnosis(now, was, stock, diagnosis):
    out = engine.diagnose(now, was, stock, RULES)
    assert out["diagnosis"] == diagnosis
    assert bool(out["how"]) == (diagnosis in engine.FIXES)


def test_both_parts_always_add_up():
    rnd = random.Random(3)
    for _ in range(500):
        was, now = (_figures(rnd.randint(1, 5000), rnd.randint(0, 500)) for _ in "ab")
        lost, visits, conversion = engine._split(now, was, D(1))
        assert lost == visits + conversion == was["units"] - now["units"]


def test_a_gain_on_one_side_is_said():
    out = engine.diagnose(_figures(5000, 200), _figures(4000, 400), 5, RULES)
    assert out["diagnosis"] == "conversion" and "访客增加补回约" in out["why"]


def test_big_reports_stay_fast_and_exact():
    # 90% of 100,000 views, give or take 1.645 standard errors of 95.
    assert ads_engine.at_most(89_844, 100_000, .9) == pytest.approx(.05, abs=.002)
    assert ads_engine.at_most(90_156, 100_000, .9) == pytest.approx(.95, abs=.002)
    assert ads_engine.at_most(80_000, 100_000, .9) == 0


# ---- which periods ------------------------------------------------------------------
def _days(first, last):
    return TODAY - timedelta(days=first), TODAY - timedelta(days=last)


def test_the_page_asks_for_two_periods_that_line_up():
    for back in range(7):
        now, was = engine.wanted([], TODAY - timedelta(days=back), RULES)
        assert now[1].weekday() == was[1].weekday() == 5           # Saturdays
        assert engine.days_of(now) == engine.days_of(was) == 28
        assert was[1] == now[0] - timedelta(days=1)
        assert 2 <= (TODAY - timedelta(days=back) - now[1]).days <= 8
    assert engine.wanted([NOW], TODAY, RULES) == [WAS]
    assert engine.wanted([NOW, WAS], TODAY, RULES) == []
    # Four weeks later the last report is the one to compare with.
    assert len(engine.wanted([NOW, WAS], TODAY + timedelta(days=28), RULES)) == 1


def test_weekly_reports_are_put_side_by_side():
    weeks = [_days(8 + 7 * n, 2 + 7 * n) for n in range(6)]
    now, was = engine.latest(weeks, RULES)
    assert (now, was) == (weeks[0], weeks[1:5])


def test_overlapping_and_far_reports_are_not_compared():
    now = _days(29, 2)
    assert engine.latest([now, _days(36, 9)], RULES) == (now, [])           # overlaps
    assert engine.latest([now, _days(70, 43)], RULES) == (now, [])          # two weeks apart
    assert engine.latest([now, _days(62, 35)], RULES) == (now, [_days(62, 35)])


# ---- a shop with planted problems --------------------------------------------------------
def _count(rnd, mean):
    return max(0, round(rnd.gauss(mean, mean ** .5)))


def test_planted_problems_are_found_without_false_alarms(client):
    """A failing listing sells a third less; steady products only wobble by chance."""
    rnd, truth, now, was = random.Random(20261223), {}, [], []
    plan = (("buy_button", 5, 1, 1), ("conversion", 8, 1, .65), ("visits", 8, .65, 1),
            ("fine", 60, 1, 1))
    for kind, many, visits, rate in plan:
        for i in range(many):
            asin = f"B0{kind[:2].upper()}{i:06d}"
            truth[asin] = kind
            _product(client, asin, stock="50")
            was.append(_row(_count(rnd, 3000), _count(rnd, 300), asin=asin))
            now.append(_row(_count(rnd, 3000 * visits), _count(rnd, 300 * visits * rate),
                            asin=asin, held="75%" if kind == "buy_button" else "97%"))
    _traffic(client, *now)
    _traffic(client, *was, period=WAS)
    said = {asin: p["verdict"] for asin, p in _found(client).items() if asin in truth}
    for kind in ("buy_button", "conversion", "visits"):
        assert [said[a] for a, k in truth.items() if k == kind] == [kind] * list(
            truth.values()).count(kind)
    alarms = [said[a] for a, k in truth.items() if k == "fine" and said[a] != "fine"]
    assert len(alarms) <= 2                      # of 60; chance rarely takes 15% off 300


# ---- where shoppers drop out ---------------------------------------------------------
def _search(term="yoga mat", seen=(100_000, 3000), clicked=(5000, 150), bought=(500, 15)):
    return dict(zip(("all_impressions", "impressions", "all_clicks", "clicks", "all_orders",
                     "orders"), (*seen, *clicked, *bought)), term=term)


@pytest.mark.parametrize("now, search, diagnosis", [
    (_figures(2000, 200), _search(), "unseen"),                         # seen too rarely
    (_figures(2000, 200), _search(clicked=(5000, 60)), "unclicked"),    # 150 expected
    (_figures(4000, 200), _search(bought=(500, 3)), "unbought"),        # 15 expected
    (_figures(4000, 200), _search(), "conversion"),                     # buys like the others
    (_figures(4000, 400), _search(clicked=(5000, 60)), "fine")])        # nothing was lost
def test_the_search_query_report_splits_the_diagnosis(now, search, diagnosis):
    out = engine.diagnose(now, _figures(4000, 400), 50, RULES, [search])
    assert out["diagnosis"] == diagnosis
    assert [s["term"] for s in out["searches"]] == (
        ["yoga mat"] if diagnosis.startswith("un") else [])


def test_searches_are_compared_one_by_one():
    """A search where nobody clicks much must not look like the product's own fault."""
    rows = [_search("a", (100_000, 9000), (1000, 90), (90, 8)),
            _search("b", (10_000, 100), (4000, 40), (400, 4))]
    # Together it has 8.3% of impressions and 2.6% of clicks, yet its fair share of each.
    out = engine.diagnose(_figures(2000, 200), _figures(4000, 400), 50, RULES, rows)
    assert out["diagnosis"] == "unseen"


def test_search_query_reports_are_used(client):
    _traffic(client, _row(2000, 200))
    _traffic(client, _row(4000, 400), period=WAS)
    assert _found(client)[ASIN]["verdict"] == "visits" and not _page(client)["has_searches"]
    out = _queries(client, _query("Yoga  Mat", (100_000, 3000), (5000, 60), (500, 6)),
                   _query("mat", (900, 9), (90, 1), (9, 0)))
    assert out["reports"][0]["product_id"] == ASIN and out["reports"][0]["rows"] == 2
    p = _found(client)[ASIN]
    assert (p["verdict"], p["label"]) == ("unclicked", "没点击")
    assert p["searches"][0] == {"term": "yoga mat", "impressions": 3.0, "clicks": 1.2,
                                "orders": 1.2}
    assert client.get("/api/acquisition/ads").get_json()["markets"] == []     # not an ad report


def test_weekly_search_reports_add_up_and_never_count_twice(client):
    _traffic(client, _row(2000, 200))
    _traffic(client, _row(4000, 400), period=WAS)
    first = ("[\"B0ABCD1234\"]",)
    for n in range(4):                      # 15 clicks where 37 were due, four times
        week = (NOW[0] + timedelta(days=7 * n), NOW[0] + timedelta(days=7 * n + 6))
        _queries(client, _query("mat", (25_000, 750), (1250, 15), (125, 2), day=week[1]),
                 period=week, first=first)
    assert "应有约 150 次点击，实际 60 次" in _found(client)[ASIN]["why"]
    _queries(client, _query("mat", (100_000, 3000), (5000, 61), (500, 6)), first=first)
    # The month overlaps the weeks. The newest first day wins among reports of the same end.
    assert "实际 60 次" in _found(client)[ASIN]["why"]


# ---- reading reports ------------------------------------------------------------------
def test_chinese_and_excel_reports_are_read(client):
    header = ["（父）ASIN", "（子）ASIN", "标题", "会话数 - 总计", "页面浏览量 - 总计",
              "推荐报价（购买按钮）百分比", "已订购商品数量", "已订购商品销售额"]
    row = ["B0PARENT01", ASIN, "垫子", "4,000", "8,000", "98.5%", "400", "US$10,000.00"]
    _upload(client, ("报告.csv", _csv(header, [row], encoding="gb18030")), period=WAS)
    book = Workbook()
    book.active.append(TRAFFIC)
    book.active.append(["B0PARENT01", ASIN, "Yoga mat", None, None, 3900, 9, 7800, .985, 273, 1,
                        .07, "US$6,825.00"])
    book.active["I2"].number_format = "0.00%"
    out = io.BytesIO()
    book.save(out)
    _upload(client, ("report.xlsx", out.getvalue()))
    p = _found(client)[ASIN]
    assert p["now"] == {"sessions": 3900, "units": 273, "conversion": 7.0, "buy_button": 98.5}
    assert p["was"] == {"sessions": 4000, "units": 400, "conversion": 10.0}
    assert (p["verdict"], p["stake"]) == ("conversion", 1397)            # 127 x $11


@pytest.mark.parametrize("header, row, message", [
    (TRAFFIC[:1] + TRAFFIC[2:], _row(9, 1)[:1] + _row(9, 1)[2:], "按父商品"),
    (TRAFFIC[:5] + TRAFFIC[7:], _row(9, 1)[:5] + _row(9, 1)[7:], "认不出"),
    (TRAFFIC[:8] + TRAFFIC[9:], _row(9, 1)[:8] + _row(9, 1)[9:], "购买按钮百分比"),
    (TRAFFIC, _row(9, 1, asin="mat"), "ASIN 的格式不对"),
    (TRAFFIC, _row(9, 1, held="0.985"), "1% 还是 100%"),
    (TRAFFIC, _row(9, 1, held="198%"), "购买按钮百分比不对"),
    (TRAFFIC, [*_row(9, 1)[:5], "9,5", *_row(9, 1)[6:]], "不是数字"),
    (TRAFFIC, [*_row(9, 1)[:5], "", *_row(9, 1)[6:]], "（空）"),
    (["Date", "Campaign Name", "Clicks"], ["2026-12-01", "C1", 3], "广告词清理"),
    (["Name", "Price"], ["mat", 3], "认不出")])
def test_unreadable_reports_are_refused_whole(client, header, row, message):
    good = _row(4000, 400, asin="B0GOOD0001") if header == TRAFFIC else None
    out = _upload(client, ("r.csv", _csv(header, [r for r in (good, row) if r])), status=400)
    assert message in out["error"]
    with db.session_scope() as s:
        assert s.query(AcqTraffic).count() == 0


def test_a_report_by_sku_is_refused(client):
    """Its visits would count twice."""
    assert "出现了两次" in _traffic(client, _row(90, 9), _row(90, 9), status=400)["error"]


def test_ad_uploads_point_to_the_right_place(client):
    r = client.post("/api/acquisition/ads", data={
        "files": [(io.BytesIO(_csv(TRAFFIC, [_row(9, 1)])), "r.csv")]})
    assert r.status_code == 400 and "流失诊断" in r.get_json()["error"]


@pytest.mark.parametrize("period, message", [
    (("", ""), "请填写"), (("2026-02-30", "2026-03-20"), "请填写"),
    ((NOW[1], NOW[0]), "早于"), (_days(4, 2), "7 到 31 天"), (_days(90, 2), "7 到 31 天"),
    (_days(27, 0), "还没过完")])
def test_impossible_periods_are_refused(client, period, message):
    assert message in _traffic(client, _row(9, 1), period=period, status=400)["error"]


def test_the_same_file_for_other_dates_is_a_slip(client):
    _traffic(client, _row(4000, 400))
    out = _traffic(client, _row(4000, 400), period=WAS, status=400)
    assert str(NOW[0]) in out["error"]
    _traffic(client, _row(4000, 401), period=NOW)                  # the same days: replaced
    assert _found(client)[ASIN]["now"]["units"] == 401
    with db.session_scope() as s:
        assert s.query(AcqTraffic).count() == 1


def test_two_sites_are_never_mixed(client):
    _traffic(client, _row(4000, 400), period=WAS)
    assert "同一个站点" in _traffic(client, _row(4000, 200, sign="£"), status=400)["error"]
    assert "不同的币种" in _traffic(client, _row(9, 1), _row(9, 1, asin="B0OTHER001", sign="€"),
                                    status=400)["error"]


def test_search_query_reports_say_what_they_are_about(client):
    row = _query("mat", (900, 9), (90, 1), (9, 0))
    assert "哪个商品" in _queries(client, row, first=None, status=400)["error"]
    assert _queries(client, row, first=None, product_id=ASIN)["reports"][0]["rows"] == 1
    assert "不是你选的" in _queries(client, row, product_id="B0OTHER001", status=400)["error"]
    stray = _query("mat", (900, 9), (90, 1), (9, 0), day=WAS[0])
    assert "报告日期" in _queries(client, stray, status=400)["error"]
    more = _query("mat", (900, 901), (90, 1), (9, 0))
    assert "还多" in _queries(client, more, status=400)["error"]
    brand = [c.replace("ASIN", "Brand") for c in QUERIES]
    out = _upload(client, ("b.csv", _csv(brand, [row])), product_id=ASIN, status=400)
    assert "ASIN 视图" in out["error"]


def test_dates_the_file_states_win(client):
    week = (NOW[0], NOW[0] + timedelta(days=6))
    out = _queries(client, _query("mat", (900, 9), (90, 1), (9, 0), day=week[1]),
                   first=(f"[\"{ASIN}\"]", "[\"Weekly\"]", f"Week 44 | {week[0]} - {week[1]}"))
    assert (out["reports"][0]["date_from"], out["reports"][0]["date_to"]) == tuple(
        map(str, week))


def test_a_report_can_be_deleted(client):
    _traffic(client, _row(4000, 400))
    _queries(client, _query("mat", (900, 9), (90, 1), (9, 0)))
    assert [r["kind"] for r in _page(client)["reports"]] == ["queries", "traffic"]
    where = {"from": str(NOW[0]), "to": str(NOW[1])}

    def delete(**kw):
        return client.delete("/api/acquisition/traffic", query_string={**where, **kw})

    assert delete(kind="ads").status_code == 400
    assert delete(kind="traffic").get_json()["deleted"] == 1
    assert delete(kind="traffic").status_code == 404
    assert delete(kind="queries", product_id="B0OTHER001").status_code == 404
    assert delete(kind="queries", product_id=ASIN).status_code == 200
    assert _page(client)["now"] is None


# ---- the page ---------------------------------------------------------------------------
def test_products_the_report_or_the_sheet_does_not_have(client):
    _product(client, "B0NOVISIT1", name="没人看")
    _product(client, "B0VANISHED", name="下架了")
    _traffic(client, _row(4000, 400), _row(500, 50, asin="B0OTHER001"))
    _traffic(client, _row(4000, 400), _row(900, 90, asin="B0VANISHED"), period=WAS)
    page, found = _page(client), _found(client)
    assert [p["title"] for p in page["unlisted"]] == ["没人看"]
    assert page["others"] == [{"product_id": "B0OTHER001", "units": 50, "sessions": 500}]
    assert found["B0VANISHED"]["verdict"] == "visits" and "下架" in found["B0VANISHED"]["why"]


def test_skus_of_one_product_count_together(client):
    _product(client, sku="B", stock="0", product_cost="8")            # the first has 50 in stock
    _traffic(client, _row(4000, 200))
    _traffic(client, _row(4000, 400), period=WAS)
    p = _found(client)[ASIN]
    assert (p["verdict"], p["stake"]) == ("conversion", 1800)      # 200 x $9, the least earned


def test_missing_costs_give_a_diagnosis_without_money(client):
    _product(client, "B0NOCOSTS1", product_cost="", stock="")
    rows = [_row(4000, 200, asin="B0NOCOSTS1")], [_row(4000, 400, asin="B0NOCOSTS1")]
    _traffic(client, *rows[0])
    _traffic(client, *rows[1], period=WAS)
    p = _found(client)["B0NOCOSTS1"]
    assert (p["verdict"], p["stake"]) == ("conversion", None)
    assert _overview(client)["actions"]["items"] == []


def _ad(term, clicks, orders, day, group="G1"):
    return [day.isoformat(), "USD", "C1", group, "mat", "BROAD", term, clicks,
            f"{clicks * .8:.2f}", orders, ASIN]


def _ads(client, *lines):
    head = ["Date", "Currency", "Campaign Name", "Ad Group Name", "Targeting", "Match Type",
            "Customer Search Term", "Clicks", "Spend", "7 Day Total Orders (#)",
            "Advertised ASIN"]
    r = client.post("/api/acquisition/ads", data={
        "files": [(io.BytesIO(_csv(head, lines)), "t.csv")]})
    assert r.status_code == 200, r.get_json()


def _since(day, *ago):
    return [day - timedelta(days=n) for n in ago]


def test_weekly_holds_both_kinds_by_money(client):
    _ads(client, _ad("waste", 40, 0, TODAY - timedelta(days=8)),
         _ad("tail", 1, 0, TODAY - timedelta(days=1)))
    _traffic(client, _row(3900, 273))
    assert [i["type"] for i in _overview(client)["actions"]["items"]] == ["term"]
    _traffic(client, _row(4000, 400), period=WAS)
    items = _overview(client)["actions"]["items"]
    assert [(i["type"], i["label"], i["stake"]) for i in items] == [
        ("product", "转化下降", 1397), ("term", "停投", 32)]


@pytest.mark.parametrize("stock, held, reason", [
    ("0", "98%", "缺货，先补货"), ("9", "50%", "先拿回购买按钮")])
def test_no_more_ads_for_a_product_that_cannot_sell(client, stock, held, reason):
    good = _ad("great", 40, 12, TODAY - timedelta(days=8))
    _ads(client, good, _ad("waste", 40, 0, TODAY - timedelta(days=8)),
         _ad("tail", 1, 0, TODAY - timedelta(days=1)))
    assert {i["label"] for i in _overview(client)["actions"]["items"]} == {"单独投放", "停投"}
    pk = client.get("/api/acquisition").get_json()["products"][0]["id"]
    client.post(f"/api/acquisition/products/{pk}", json={**PRODUCT, "stock": stock})
    _traffic(client, _row(4000, 400, held=held))
    _traffic(client, _row(4000, 401), period=WAS)
    assert "单独投放" not in [i["label"] for i in _overview(client)["actions"]["items"]]
    terms = {t["term"]: t for t in client.get("/api/acquisition/ads").get_json()["terms"]}
    assert terms["great"]["hold"] == reason and terms["waste"]["hold"] is None


def test_old_reports_give_no_weekly_actions(client, monkeypatch):
    _traffic(client, _row(3900, 273))
    _traffic(client, _row(4000, 400), period=WAS)
    _on(monkeypatch, NOW[1] + timedelta(days=22))
    actions = _overview(client)["actions"]
    assert actions["items"] == [] and actions["stale"] and _page(client)["stale"]


# ---- answers and 效果追踪 ------------------------------------------------------------------
def _later(weeks, first=NOW):
    return tuple(d + timedelta(days=7 * weeks) for d in first)


def test_done_waits_for_a_report_that_starts_later(client, monkeypatch):
    _traffic(client, _row(3900, 273))
    _traffic(client, _row(4000, 400), period=WAS)
    _answer(client, _found(client)[ASIN]["key"], "done")
    data = _overview(client)
    assert data["actions"]["items"] == []
    assert [(r["title"], r["label"], r["state_label"]) for r in data["results"]] == [
        ("瑜伽垫", "转化下降", "等数据")]
    # Two weeks on, the newest report still holds days before the fix.
    _on(monkeypatch, TODAY + timedelta(days=14))
    _traffic(client, _row(3800, 230), period=_later(2))
    assert _overview(client)["results"][0]["state"] == "waiting"
    # Every day of this one follows the fix, and conversion is back.
    _on(monkeypatch, TODAY + timedelta(days=42))
    _traffic(client, _row(3950, 395), period=_later(6))
    result = _overview(client)["results"][0]
    assert (result["state_label"], result["before"], result["after"]) == ("变好", 7.0, 10.0)
    assert result["aim"] == "conversion"


def test_the_same_problem_after_a_fix_comes_back(client, monkeypatch):
    _traffic(client, _row(4000, 400, held="60%"))
    first = _found(client)[ASIN]
    _answer(client, first["key"], "done")
    assert _found(client)[ASIN]["answer"]["label"] == "已做"
    _on(monkeypatch, TODAY + timedelta(days=42))
    _traffic(client, _row(4000, 390, held="61%"), period=_later(6))
    again = _found(client)[ASIN]
    assert again["verdict"] == "buy_button" and again["answer"] is None
    assert again["key"] != first["key"]
    assert _overview(client)["results"][0]["state_label"] == "看不出"      # 400 to 390 units
    _answer(client, again["key"], "done")
    # The report in hand ends before the second fix, so it speaks for the first one only.
    assert [r["state"] for r in _overview(client)["results"]] == ["waiting", "unclear"]
    _on(monkeypatch, TODAY + timedelta(days=84))
    _traffic(client, _row(4000, 700, held="99%"), period=_later(12))
    assert [r["state"] for r in _overview(client)["results"]] == ["better", "unclear"]


def test_declined_comes_back_only_for_a_new_fall(client, monkeypatch):
    _traffic(client, _row(3900, 273))
    _traffic(client, _row(4000, 400), period=WAS)
    _answer(client, _found(client)[ASIN]["key"], "declined")
    _on(monkeypatch, TODAY + timedelta(days=35))
    _traffic(client, _row(3900, 170), period=_later(5))     # compared with days before the answer
    p = _found(client)[ASIN]
    assert p["verdict"] == "conversion" and p["answer"]["label"] == "不做"
    # Now both periods follow the answer, so this is another fall.
    _on(monkeypatch, TODAY + timedelta(days=91))
    _traffic(client, _row(3900, 171), period=_later(9))
    _traffic(client, _row(3900, 100), period=_later(13))
    p = _found(client)[ASIN]
    assert p["verdict"] == "conversion" and p["answer"] is None


def test_later_comes_back_after_a_week_and_an_answer_can_be_undone(client, monkeypatch):
    _traffic(client, _row(3900, 273))
    _traffic(client, _row(4000, 400), period=WAS)
    key = _found(client)[ASIN]["key"]
    _answer(client, key, "later")
    assert _overview(client)["actions"]["items"] == [] == _overview(client)["results"]
    pk = _found(client)[ASIN]["answer"]["id"]
    assert client.delete(f"/api/acquisition/actions/{pk}").status_code == 200
    assert _found(client)[ASIN]["answer"] is None
    _answer(client, key, "later")
    _on(monkeypatch, TODAY + timedelta(days=7))
    assert len(_overview(client)["actions"]["items"]) == 1


def test_only_problems_can_be_answered(client):
    _traffic(client, _row(4000, 400))
    _traffic(client, _row(4000, 402), period=WAS)
    p = _found(client)[ASIN]
    assert (p["verdict"], p["fix"]) == ("fine", False)
    _answer(client, p["key"], "done", 409)


def _follow(client, monkeypatch, verdict, before, after, days=21):
    """Mark one term's suggestion 已做, then upload `days` settled days that follow."""
    settled = [TODAY - timedelta(days=n) for n in range(8, 58)]
    tail = [_ad("tail", 1, 0, d) for d in settled] + [_ad("tail", 1, 0, TODAY)]
    _ads(client, *tail, *[_ad("yoga mat", *before, d) for d in settled])
    terms = {t["term"]: t for t in client.get("/api/acquisition/ads").get_json()["terms"]}
    assert terms["yoga mat"]["verdict"] == verdict
    _answer(client, terms["yoga mat"]["key"], "done")
    assert _overview(client)["results"][0]["state"] == "waiting"
    today = TODAY + timedelta(days=days + 7)
    _on(monkeypatch, today + timedelta(days=1))
    new = [TODAY + timedelta(days=n) for n in range(1, days + 8)]
    _ads(client, *[_ad("tail", 1, 0, d) for d in new],
         *[_ad("yoga mat", *line, d, group) for d in new for group, line in after.items()
           if line[0]])
    return next(r for r in _overview(client)["results"] if r["title"] == "yoga mat")


def test_a_stopped_term_that_stopped_is_better(client, monkeypatch):
    r = _follow(client, monkeypatch, "stop", (2, 0), {"G1": (0, 0)})
    assert (r["state_label"], r["before"], r["after"], r["still_clicks"]) == ("变好", -11.2, 0, 0)


def test_a_stopped_term_that_still_gets_clicks_says_so(client, monkeypatch):
    r = _follow(client, monkeypatch, "stop", (2, 0), {"G1": (2, 0)})
    assert (r["state_label"], r["still_clicks"]) == ("看不出", 42)


def test_a_raised_term_that_loses_is_worse(client, monkeypatch):
    # 1 order from 3 clicks a day, then none.
    r = _follow(client, monkeypatch, "isolate", (3, 1), {"G1": (3, 0)})
    assert (r["state_label"], r["before"], r["after"]) == ("变差", 60.2, -16.8)


def test_a_new_keyword_is_followed_in_the_whole_account(client, monkeypatch):
    # Its orders move to the new ad group: the old place alone would look like a loss.
    r = _follow(client, monkeypatch, "isolate", (3, 1), {"G1": (0, 0), "精准": (6, 2)})
    assert (r["state_label"], r["after"]) == ("变好", 120.4)


def test_a_change_is_followed_until_the_next_one():
    """Two changes to one term: the days after the second say nothing about the first."""
    key, start = ("", "USD", "C1", "G1", "mat"), TODAY - timedelta(days=60)
    rows = [{"country": "", "currency": "USD", "campaign": "C1", "ad_group": "G1", "term": "mat",
             "day": start + timedelta(days=n), "as_of": TODAY, "clicks": 1, "orders": 0,
             "spend": D(1)} for n in range(51)]
    markets = {key[:2]: {"days": {r["day"] for r in rows}}}

    def follow(*days):
        return ads_engine.follow(rows, markets, [
            {"id": n, "key": key, "day": start + timedelta(days=d), "everywhere": False}
            for n, d in enumerate(days)], ADS_RULES)

    assert {k: v["clicks"] for k, v in follow(0, 20).items()} == {0: 20, 1: 30}
    assert list(follow(0, 13)) == [1]                      # changed again too soon to tell


def test_too_few_days_say_nothing(client, monkeypatch):
    assert _follow(client, monkeypatch, "stop", (2, 0), {"G1": (0, 0)}, 13)["state"] == "waiting"


def test_no_change_is_rarely_called_one():
    """Nothing changed: chance alone may fool a verdict one time in twenty on each side."""
    rnd, said = random.Random(7), []
    for _ in range(2000):
        clicks = [_count(rnd, 2 * days) for days in (50, 42)]
        orders = [sum(rnd.random() < .1 for _ in range(c)) for c in clicks]
        base, after = ({"clicks": c, "orders": o, "spend": D(c) * D("0.8"), "days": days,
                        "kept": 11} for c, o, days in zip(clicks, orders, (50, 42)))
        said.append(ads_engine.outcome("lower", base, after, ADS_RULES)["state"])
    assert said.count("better") <= 100 and said.count("worse") <= 100


# ---- accounts and settings ---------------------------------------------------------------
def test_companies_are_kept_apart(client):
    _traffic(client, _row(3900, 273))
    _traffic(client, _row(4000, 400), period=WAS)
    _queries(client, _query("mat", (900, 9), (90, 1), (9, 0)))
    key, other = _found(client)[ASIN]["key"], _client("b@example.com")
    _product(other)
    page = _page(other)
    assert page["now"] is None and page["reports"] == [] and page["products"] == []
    _answer(other, key, "done", 409)
    r = other.delete("/api/acquisition/traffic", query_string={
        "kind": "traffic", "from": str(NOW[0]), "to": str(NOW[1])})
    assert r.status_code == 404
    _traffic(other, _row(4000, 100, sign="£"))                   # its own site
    assert _found(client)[ASIN]["now"]["units"] == 273
    with db.session_scope() as s:
        assert (s.query(AcqTraffic).count(), s.query(AcqSearchTerm).count()) == (3, 1)
        assert s.query(AcqAction).count() == 0


def test_clearing_ads_keeps_the_search_query_reports(client):
    _queries(client, _query("mat", (900, 9), (90, 1), (9, 0)))
    assert client.delete("/api/acquisition/ads").get_json()["deleted"] == 0
    assert len(_page(client)["reports"]) == 1


def test_sign_in_and_uploads_are_checked(client):
    anonymous = app.app.test_client()
    for method in ("get", "post", "delete"):
        assert getattr(anonymous, method)("/api/acquisition/traffic").status_code == 401
    assert client.post("/api/acquisition/traffic").status_code == 400
    assert "可执行" in _upload(client, ("r.csv", b"MZ\x90\x00" + b"0" * 64), status=400)["error"]


def test_broken_rules_stop_the_start(monkeypatch):
    real = acq_costs.load_yaml
    for part, change in (("rules", {"chance": 0}), ("columns", {"traffic": {"visits": ["x"]}})):
        monkeypatch.setattr(acq_costs, "load_yaml", lambda name: {**real(name), **(
            {part: {**real(name)[part], **change}} if name == "amazon_traffic" else {})})
        with pytest.raises(acq_costs.PackError):
            acq_actions.validate_packs()
