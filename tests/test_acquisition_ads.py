"""
test_acquisition_ads.py — AI 获客 step 2: 广告词清理 and 本周行动.

  - The worked examples of the design doc give the same verdicts, bids and profits here.
  - A simulated shop with planted problems: how many are found, how many false alarms.
  - Reports: old, new and Chinese column names; all or nothing; no guessed date, currency
    or number; overlapping files in any order; days Amazon still credits are left out.
  - The seller's answers: 已做 judges afresh, 不做 stays away, 稍后 comes back, all undoable.
  - Every row belongs to one company, and a shopper's search can never become a formula.

Network-free, no model. Run from the project root:

    .venv/bin/python -m pytest tests/test_acquisition_ads.py -v
"""
import csv
import io
import os
import random
import sys
from datetime import timedelta
from decimal import Decimal as D
from math import comb

import pytest
from openpyxl import Workbook, load_workbook

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import (acq_actions, acq_costs, acq_imports, db,  # noqa: E402
                        operator_items)
from agent_team import acq_amazon_engine as engine  # noqa: E402
from agent_team.customers import CustomerStore  # noqa: E402
from agent_team.models import AcqAction, AcqSearchTerm  # noqa: E402

RULES = acq_imports.ads_pack()["rules"]
# The design doc's example: $25 price, $14 of other costs, $5 to keep: 11 earned, 6 to spend.
PRODUCT = {"platform": "amazon", "product_id": "B0ABCD1234", "name": "瑜伽垫", "currency": "USD",
           "price": "25", "product_cost": "6", "shipping_cost": "4.25", "fee_pct": "15",
           "keep_profit": "5"}
OLD = ["Date", "Portfolio name", "Currency", "Campaign Name", "Ad Group Name", "Targeting",
       "Match Type", "Customer Search Term", "Impressions", "Clicks",
       "Click-Thru Rate (CTR)", "Cost Per Click (CPC)", "Spend", "7 Day Total Sales ",
       "Total Advertising Cost of Sales (ACOS) ", "7 Day Total Orders (#)"]
PRODUCTS = ["Start Date", "End Date", "Campaign Name", "Ad Group Name", "Advertised SKU",
            "Advertised ASIN", "Clicks"]
END = operator_items.business_today() - timedelta(days=1)     # the last day of a report
SETTLED = END - timedelta(days=7)                             # its last day that counts


@pytest.fixture
def client(tmp_path, monkeypatch):
    db.init_db(str(tmp_path / "brain.db"))
    monkeypatch.setattr(app, "CUSTOMERS", CustomerStore())
    monkeypatch.setenv("SIGNUP_ALLOWED_EMAILS", "b@example.com")
    client = _client("a@example.com")
    assert client.post("/api/acquisition/products", json=PRODUCT).status_code == 200
    return client


def _client(email):
    client = app.app.test_client()
    r = client.post("/api/signup", json={"name": "a", "email": email, "password": "password1"})
    assert r.status_code == 200, r.get_json()
    return client


def _csv(header, rows, encoding="utf-8"):
    out = io.StringIO()
    csv.writer(out).writerows([header, *rows])
    return out.getvalue().encode(encoding)


def _line(term, clicks, orders, *, spend=None, day=SETTLED, match="BROAD", campaign="C1",
          group="G1", targeting="mat", currency="USD"):
    spend = clicks * 0.8 if spend is None else spend
    return [day.isoformat(), "", currency, campaign, group, targeting, match, term, clicks * 9,
            clicks, "1%", "$0.80", f"${spend:,.2f}", orders * 25, "", orders]


# A line that only moves the report's last day on, so SETTLED counts.
TAIL = _line("tail", 1, 0, day=END)


def _advert(campaign="C1", group="G1", asin="B0ABCD1234", sku="", clicks=9, end=END):
    return [(end - timedelta(days=59)).isoformat(), end.isoformat(), campaign, group, sku,
            asin, clicks]


def _upload(client, *files, currency="", status=200):
    r = client.post("/api/acquisition/ads", data={
        "currency": currency,
        "files": [(io.BytesIO(raw), name) for name, raw in files]})
    assert r.status_code == status, r.get_json()
    return r.get_json()


def _ads(client, *lines, adverts=(_advert(),), tail=True):
    files = [("terms.csv", _csv(OLD, [*lines, *([TAIL] if tail else [])]))]
    if adverts:
        files.append(("products.csv", _csv(PRODUCTS, adverts)))
    return _upload(client, *files)


def _page(client):
    r = client.get("/api/acquisition/ads")
    assert r.status_code == 200
    return r.get_json()


def _terms(client):
    return {t["term"]: t for t in _page(client)["terms"]}


def _weekly(client):
    return client.get("/api/acquisition").get_json()["actions"]


def _answer(client, key, decision, status=200):
    r = client.post("/api/acquisition/actions", json={"keys": [key], "decision": decision})
    assert r.status_code == status, r.get_json()


# ---- one term -------------------------------------------------------------------
def _judged(clicks, orders, spend, average="0.1", **kw):
    return engine.judge_term(clicks, orders, D(spend), D(11), D(6), D(average), RULES, **kw)


@pytest.mark.parametrize("clicks, spend, orders, profit, verdict, bid", [
    (40, 32, 0, -32, "stop", None), (60, 48, 3, -15, "lower", D("0.60")),
    (40, 32, 12, 100, "raise", D("1.00")), (12, "9.60", 0, D("-9.60"), "watch", None)])
def test_worked_examples(clicks, spend, orders, profit, verdict, bid):
    out = _judged(clicks, orders, spend)
    assert (out["verdict"], out["bid"], out["profit"]) == (verdict, bid, profit)


def test_chance_is_exact():
    for clicks, chance in ((12, .0727), (60, .1333), (400, .02)):
        for orders in (0, 1, 5, 11):
            exact = sum(comb(clicks, k) * chance ** k * (1 - chance) ** (clicks - k)
                        for k in range(orders + 1))
            assert engine.at_most(orders, clicks, chance) == pytest.approx(exact)
    assert engine.at_most(5, 5, .5) == 1 and engine.at_most(0, 5, 1.2) == 0
    assert 0 < engine.at_most(900, 100_000, .01) < .01            # no overflow


def test_a_bid_moves_at_most_a_quarter_and_never_the_wrong_way():
    for average in ("0", "0.05", "0.1", "0.5"):
        for clicks in (20, 60, 200):
            for orders in range(0, clicks, 3):
                out = _judged(clicks, orders, clicks * D("0.8"), average)
                if out["verdict"] == "lower":
                    assert D("0.60") <= out["bid"] < D("0.80")
                elif out["verdict"] == "raise":
                    assert D("0.80") < out["bid"] <= D("1.00")
                elif out["verdict"] == "stop" and orders >= 3:
                    assert out["bid"] is None or out["bid"] < D("0.80")
                else:
                    assert out["bid"] is None


def test_a_term_that_sells_but_loses_shows_the_bid_to_keep_it():
    out = _judged(231, 14, "254.10")              # $1.10 a click needs 10% to break even
    assert (out["verdict"], out["bid"]) == ("stop", D("0.39"))
    assert _judged(79, 1, "71.10")["bid"] is None


def test_a_few_lucky_orders_raise_nothing():
    assert _judged(3, 2, "0.30")["verdict"] == "watch"
    assert _judged(1, 2, "0.10")["verdict"] == "watch"          # one click, two orders


def test_brand_words_are_never_stopped():
    assert _judged(40, 0, 32)["verdict"] == "stop"
    out = _judged(40, 0, 32, brand=True)
    assert out["verdict"] == "lower" and "品牌词" in out["why"]
    assert "品牌词" not in _judged(60, 3, 48, brand=True)["why"]     # lowered for its results
    assert engine.is_brand("acme yoga mat", ["acme"])
    assert not engine.is_brand("acmeology", ["acme"])
    assert engine.is_brand("买小米手机", ["小米"])


def test_yen_bids_have_no_decimals():
    out = engine.judge_term(60, 3, D(4800), D(1100), D(600), D("0.1"), RULES, whole=True)
    assert out["verdict"] == "lower" and out["bid"] == 60


# ---- a simulated shop with planted problems ---------------------------------------
def test_planted_problems_are_found_without_false_alarms(client):
    """$0.80 a click: 7.3% of clicks must buy to break even, 13.3% to keep the profit."""
    rnd, truth, lines = random.Random(20261223), {}, []
    for kind, count, rate in (("waste", 20, .02), ("great", 15, .30), ("fine", 80, .15)):
        for i in range(count):
            term = f"{kind} {i}"
            truth[term] = kind
            for back in range(50):
                clicks = rnd.choice((2, 3, 4))
                orders = sum(rnd.random() < rate for _ in range(clicks))
                lines.append(_line(term, clicks, orders, day=END - timedelta(days=back)))
    _ads(client, *lines, tail=False)
    said = {t["term"]: t["verdict"] for t in _page(client)["terms"]}
    waste = [said[t] for t, kind in truth.items() if kind == "waste"]
    great = [said[t] for t, kind in truth.items() if kind == "great"]
    fine = [said[t] for t, kind in truth.items() if kind == "fine"]
    # About 129 clicks each: every wasteful term is caught, and the maths expects 88% of
    # them to be sure enough for 停投 (17 or 18 of 20, give or take).
    assert set(waste) <= {"stop", "lower"} and waste.count("stop") >= 15
    assert great.count("isolate") == 15
    assert fine.count("stop") == 0 and fine.count("lower") <= 4       # 5% by chance


# ---- reading reports ------------------------------------------------------------
NEW = ["Date", "Campaign name", "Ad group name", "Targeting", "Match type", "Search term",
       "Impressions", "Clicks", "Total cost (USD)", "Purchases", "Sales", "Sales (halo)"]
CHINESE = ["日期", "币种", "广告活动名称", "广告组名称", "投放", "匹配类型", "客户搜索词", "展示量",
           "点击量", "花费", "7天总销售额(￥)", "7天总订单数(#)"]


@pytest.mark.parametrize("header, line, encoding", [
    (NEW, ["", "C1", "G1", "close-match", "", "Yoga  Mat", 90, 40, "32.00", 0, 0, 0], "utf-8"),
    (CHINESE, ["", "USD", "C1", "G1", "mat", "广泛匹配", "yoga mat", 90, 40, "$32.00", 0, 0],
     "gb18030")])
def test_new_and_chinese_column_names(client, header, line, encoding):
    days = [SETTLED.strftime("%b %d, %Y"), END.strftime("%b %d, %Y")]
    rows = [[d, *line[1:]] for d in days]
    out = _upload(client, ("r.csv", _csv(header, rows, encoding)),
                  ("p.csv", _csv(PRODUCTS, [_advert()])))
    assert [r["kind"] for r in out["reports"]] == ["ads", "products"]
    t = _terms(client)["yoga mat"]
    assert (t["verdict"], t["clicks"], t["spend"], t["currency"]) == ("stop", 40, 32.0, "USD")
    assert t["match"] == ("自动" if header is NEW else "广泛")


def test_excel_reports_are_read(client):
    book = Workbook()
    book.active.append(OLD)
    for day in (SETTLED, END):
        line = _line("yoga mat", 40, 0)
        book.active.append([day, *line[1:12], 32.0, *line[13:]])
    book.active.append(["Total", "", "", "", "", "", "", "", 1, 80, "", "", 64])
    out = io.BytesIO()
    book.save(out)
    _upload(client, ("r.xlsx", out.getvalue()), ("p.csv", _csv(PRODUCTS, [_advert()])))
    assert _terms(client)["yoga mat"]["spend"] == 32.0


def test_the_product_can_come_from_the_search_term_report(client):
    header = [*OLD, "Advertised ASIN"]
    _upload(client, ("r.csv", _csv(header, [[*_line("yoga mat", 40, 0), "B0ABCD1234"],
                                            [*TAIL, "B0ABCD1234"]])))
    page = _page(client)
    assert page["has_products"] and page["terms"][0]["verdict"] == "stop"


def _without(header, line, *names):
    keep = [i for i, h in enumerate(header) if h not in names]
    return [header[i] for i in keep], [[line[i] for i in keep]]


def _changed(**cells):
    line = _line("yoga mat", 40, 0)
    for name, value in cells.items():
        line[OLD.index({"date": "Date", "clicks": "Clicks", "spend": "Spend",
                        "orders": "7 Day Total Orders (#)", "term": "Customer Search Term",
                        "currency": "Currency"}[name])] = value
    return OLD, [line]


@pytest.mark.parametrize("header, rows, message", [
    (*_without(OLD, _line("a", 1, 0), "Date"), "缺少这些列：日期"),
    (*_without(OLD, _line("a", 1, 0), "7 Day Total Orders (#)"), "订单数"),
    (*_without(OLD, _line("a", 1, 0), "Currency"), "没有币种"),
    (["Name", "Price"], [["a", 1]], "认不出这份文件"),
    ([*OLD, "Purchases"], [[*_line("a", 1, 0), 0]], "有两列都是「订单数」"),
    (*_changed(date="03/04/2026"), "分不清月和日"),
    (*_changed(date=""), "第 2 行：日期是空的"),
    (*_changed(date="last week"), "日期看不懂"),
    (*_changed(date=(END + timedelta(days=40)).isoformat()), "还没到的日期"),
    (*_changed(clicks=""), "第 2 行：点击量不是数字"),
    (*_changed(clicks="1.5"), "点击量不对"),
    (*_changed(spend="6,50"), "花费不是数字"),
    (*_changed(orders="-1"), "订单数不对"),
    (*_changed(term=""), "搜索词是空的"),
    (*_changed(currency="XXX"), "不支持的币种"),
    (OLD, [], "没有数据")])
def test_unreadable_reports_are_refused_whole(client, header, rows, message):
    good = ("good.csv", _csv(OLD, [_line("good", 40, 0), TAIL]))
    out = _upload(client, good, ("bad.csv", _csv(header, rows)), status=400)
    assert message in out["error"] and out["error"].startswith("bad.csv")
    assert _page(client)["markets"] == []                    # the good file was not kept


def test_a_summary_report_is_refused(client):
    header = ["Start Date", "End Date", *OLD[1:]]
    line = [(END - timedelta(days=30)).isoformat(), END.isoformat(), *_line("a", 40, 0)[1:]]
    assert "每天" in _upload(client, ("r.csv", _csv(header, [line])), status=400)["error"]


def test_the_file_decides_which_part_of_a_date_is_the_month():
    read = acq_imports.read_dates
    assert {d.month for d in read(["12/25/2026", "11/03/2026"]).values()} == {12, 11}
    assert {d.month for d in read(["25/12/2026", "03/11/2026"]).values()} == {12, 11}


def test_currency_from_the_seller_is_used_only_when_the_file_has_none(client):
    header, rows = _without(OLD, _line("a", 40, 0), "Currency")
    _upload(client, ("r.csv", _csv(header, rows)), currency="EUR")
    _upload(client, ("r.csv", _csv(OLD, [TAIL])), currency="GBP")
    assert {m["currency"] for m in _page(client)["markets"]} == {"EUR", "USD"}


# ---- files over time ------------------------------------------------------------
def test_the_same_days_again_replace_the_old_ones(client):
    _ads(client, _line("yoga mat", 40, 0))
    first = _terms(client)["yoga mat"]
    _ads(client, _line("yoga mat", 40, 0))
    assert _terms(client)["yoga mat"] == first
    _ads(client, _line("yoga mat", 40, 12))
    assert _terms(client)["yoga mat"]["orders"] == 12


def test_an_older_file_never_replaces_a_newer_one(client):
    day, earlier = SETTLED - timedelta(days=3), END - timedelta(days=2)
    _ads(client, _line("yoga mat", 40, 12, day=day))
    old = [_line("yoga mat", 40, 0, day=day), _line("tail", 1, 0, day=earlier)]
    _upload(client, ("old.csv", _csv(OLD, old)))
    assert _terms(client)["yoga mat"]["orders"] == 12
    # Both in one upload: the order of the files does not matter either.
    _upload(client, ("new.csv", _csv(OLD, [_line("yoga mat", 40, 11, day=day), TAIL])),
            ("old.csv", _csv(OLD, old)))
    assert _terms(client)["yoga mat"]["orders"] == 11


def test_days_amazon_still_credits_are_left_out(client):
    _ads(client, _line("settled", 40, 0),
         _line("fresh", 40, 0, day=SETTLED + timedelta(days=1)))
    page = _page(client)
    assert [t["term"] for t in page["terms"]] == ["settled"]
    assert page["markets"][0]["to"] == SETTLED.isoformat()


def test_a_day_that_was_never_final_stays_out_after_a_later_file(client):
    # The first file ends the day after `day`; the second starts later, so `day` was only
    # ever seen before Amazon finished crediting it.
    day = END - timedelta(days=12)
    _upload(client, ("1.csv", _csv(OLD, [_line("yoga mat", 40, 0, day=day)])),
            ("p.csv", _csv(PRODUCTS, [_advert()])))
    assert _page(client)["markets"][0]["to"] is None
    _upload(client, ("2.csv", _csv(OLD, [_line("other", 40, 0), TAIL])))
    assert "yoga mat" not in _terms(client) and "other" in _terms(client)


def test_terms_without_recent_clicks_are_not_listed(client):
    _ads(client, _line("gone", 90, 0, day=END - timedelta(days=30)), _line("here", 40, 0))
    page = _page(client)
    assert [t["term"] for t in page["terms"]] == ["here"] and page["quiet"] == 1


def test_clearing_forgets_the_reports_and_keeps_the_answers(client):
    _ads(client, _line("yoga mat", 40, 0))
    _answer(client, _terms(client)["yoga mat"]["key"], "done")
    assert client.delete("/api/acquisition/ads").get_json()["deleted"] == 3
    page = _page(client)
    assert page["markets"] == [] and len(page["handled"]) == 1


# ---- which product decides --------------------------------------------------------
def _product(client, **changes):
    r = client.post("/api/acquisition/products", json={**PRODUCT, **changes})
    assert r.status_code == 200, r.get_json()


def test_several_products_use_the_strictest(client):
    _product(client, product_id="B0STRICT01", name="贵的", keep_profit="9")
    _ads(client, _line("yoga mat", 40, 8), adverts=[_advert(), _advert(asin="B0STRICT01")])
    t = _terms(client)["yoga mat"]
    assert (t["product"]["name"], t["products"], t["product"]["limit"]) == ("贵的", 2, 2.0)
    assert t["verdict"] == "lower"             # fine for the cheaper one: 20% against 13.3%
    # A product that got no clicks does not bind the others.
    _upload(client, ("p.csv", _csv(PRODUCTS, [_advert(), _advert(asin="B0STRICT01", clicks=0)])))
    assert _terms(client)["yoga mat"]["product"]["name"] == "瑜伽垫"


def test_a_product_taken_out_of_an_ad_group_stops_counting(client):
    _product(client, product_id="B0LOSS0001", name="亏的", product_cost="30")
    last_week = END - timedelta(days=7)
    _ads(client, _line("yoga mat", 40, 0), adverts=[
        _advert(end=last_week), _advert(asin="B0LOSS0001", end=last_week)])
    assert [b["reason"] for b in _page(client)["blocked"]] == ["loss"]
    # This week's daily report still has the product's old days, but not its last two weeks.
    daily = [[(END - timedelta(days=back)).isoformat(), "C1", "G1", "", asin, 5]
             for asin, first in (("B0ABCD1234", 0), ("B0LOSS0001", 14))
             for back in range(first, 30)]
    _upload(client, ("p.csv", _csv(["Date", *PRODUCTS[2:]], daily)))
    page = _page(client)
    assert page["blocked"] == [] and page["terms"][0]["verdict"] == "stop"


@pytest.mark.parametrize("change, reason", [
    (None, "no_product"), ({"product_id": "B0OTHER001"}, "no_costs"),
    ({"product_cost": ""}, "no_costs"), ({"currency": "EUR"}, "currency"),
    ({"product_cost": "30"}, "loss"), ({"keep_profit": "11"}, "no_room")])
def test_no_verdict_without_a_limit(client, change, reason):
    if change:
        pk = client.get("/api/acquisition").get_json()["products"][0]["id"]
        client.post(f"/api/acquisition/products/{pk}", json={**PRODUCT, **change})
    _ads(client, _line("yoga mat", 40, 0), adverts=[_advert()] if change else ())
    page = _page(client)
    assert page["terms"] == [] and _weekly(client)["items"] == []
    assert [(b["reason"], b["terms"], b["spend"]) for b in page["blocked"]] == [(reason, 1, 32.0)]


def test_a_sku_uses_its_own_costs(client):
    _product(client, sku="BIG", name="大号", product_cost="10")
    _ads(client, _line("yoga mat", 40, 0), adverts=[_advert(sku="BIG")])
    assert _terms(client)["yoga mat"]["product"]["name"] == "大号"


def test_a_changed_cost_changes_the_verdict_at_once(client):
    _ads(client, _line("yoga mat", 40, 6))
    assert _terms(client)["yoga mat"]["verdict"] == "watch"
    pk = client.get("/api/acquisition").get_json()["products"][0]["id"]
    client.post(f"/api/acquisition/products/{pk}", json={**PRODUCT, "keep_profit": "9"})
    assert _terms(client)["yoga mat"]["verdict"] == "lower"


# ---- where a good term belongs ------------------------------------------------------
def test_a_good_term_gets_its_own_keyword_unless_it_has_one(client):
    _ads(client, _line("alone", 40, 12), _line("direct", 40, 12, match="EXACT"),
         _line("both", 40, 12), _line("both", 5, 1, match="EXACT", campaign="C2"),
         _line("odd", 40, 12, match="GENAU"),
         adverts=[_advert(), _advert(campaign="C2")])
    page = _page(client)
    got = {(t["term"], t["campaign"]): t for t in page["terms"]}
    assert got["alone", "C1"]["verdict"] == "isolate" and got["alone", "C1"]["bid"] == 1.0
    assert got["direct", "C1"]["verdict"] == "raise"
    assert got["both", "C1"]["verdict"] == "watch" and "C2" in got["both", "C1"]["why"]
    assert got["odd", "C1"]["verdict"] == "raise"      # unknown match type: no such claim


def test_product_codes_are_marked(client):
    _ads(client, _line("b0rival001", 40, 0, match="-", targeting="substitutes"),
         _line("b0rival002", 40, 12, match="-", targeting='asin="B0RIVAL002"'),
         _line("basketball", 40, 0))
    assert {t: (v["code"], v["verdict"]) for t, v in _terms(client).items()} == {
        "b0rival001": (True, "stop"), "b0rival002": (True, "raise"),
        "basketball": (False, "stop")}


# ---- 本周行动 and the seller's answers -------------------------------------------------
def test_weekly_shows_five_by_money_at_stake(client):
    assert _weekly(client) == {"items": [], "more": 0, "has_data": False, "stale": False}
    _ads(client, *(_line(f"t{n}", 40 + n, 0) for n in range(7)))
    out = _weekly(client)
    assert [t["term"] for t in out["items"]] == ["t6", "t5", "t4", "t3", "t2"]
    assert out["more"] == 2 and out["items"][0]["stake"] == 36.8


def test_currencies_are_ordered_by_rough_worth(client):
    _product(client, product_id="B0JAPAN001", currency="JPY", price="2500", product_cost="600",
             shipping_cost="425", keep_profit="500")
    _ads(client, _line("dollars", 40, 0),
         _line("yen", 40, 0, spend=3200, currency="JPY", campaign="JP"),
         adverts=[_advert(), _advert(campaign="JP", asin="B0JAPAN001")])
    items = _weekly(client)["items"]
    assert [(t["term"], t["stake"]) for t in items] == [("dollars", 32.0), ("yen", 3200.0)]


def test_old_data_gives_no_weekly_actions(client):
    last = operator_items.business_today() - timedelta(days=RULES["stale_days"] + 1)
    _upload(client, ("r.csv", _csv(OLD, [_line("a", 40, 0, day=last - timedelta(days=7)),
                                         _line("tail", 1, 0, day=last)])),
            ("p.csv", _csv(PRODUCTS, [_advert(end=last)])))
    out = _weekly(client)
    assert out["items"] == [] and out["stale"] is True
    assert _terms(client)["a"]["verdict"] == "stop"           # still there to look at


def test_done_judges_the_term_afresh(client, monkeypatch):
    _ads(client, _line("yoga mat", 60, 3))
    t = _terms(client)["yoga mat"]
    assert t["verdict"] == "lower"
    _answer(client, t["key"], "done")
    page = _page(client)
    assert page["terms"] == [] and page["handled"][0]["bid"] == 0.6
    assert _weekly(client)["items"] == []
    with db.session_scope() as s:
        row = s.query(AcqAction).one()
        assert (row.state, row.kind, row.subject, row.stake) == ("done", "lower", "yoga mat", 30)
        assert '"orders": 3' in row.baseline_json and '"kept": 11.0' in row.baseline_json
    # Three weeks later only the clicks after the change count, and they speak for themselves.
    today = operator_items.business_today() + timedelta(days=21)
    monkeypatch.setattr(operator_items, "business_today", lambda: today)
    end = today - timedelta(days=1)
    _upload(client, ("r.csv", _csv(OLD, [
        _line("yoga mat", 60, 3), _line("yoga mat", 50, 0, day=end - timedelta(days=8)),
        _line("tail", 1, 0, day=end)])))
    t = _terms(client)["yoga mat"]
    assert (t["verdict"], t["clicks"]) == ("stop", 50)
    _answer(client, t["key"], "done")
    assert len(_page(client)["handled"]) == 2                 # both answers are kept


def test_declined_and_later(client, monkeypatch):
    _ads(client, _line("a", 40, 0), _line("b", 41, 0))
    keys = {t: v["key"] for t, v in _terms(client).items()}
    _answer(client, keys["a"], "declined")
    _answer(client, keys["b"], "later")
    assert _weekly(client)["items"] == []
    assert {t: v["answer"]["label"] for t, v in _terms(client).items()} == {
        "a": "不做", "b": "稍后"}
    today = operator_items.business_today() + timedelta(days=7)
    monkeypatch.setattr(operator_items, "business_today", lambda: today)
    assert [t["term"] for t in _weekly(client)["items"]] == ["b"]


def test_an_answer_can_be_undone(client):
    _ads(client, _line("yoga mat", 40, 0))
    before = _terms(client)["yoga mat"]
    _answer(client, before["key"], "done")
    pk = _page(client)["handled"][0]["id"]
    assert client.delete(f"/api/acquisition/actions/{pk}").status_code == 200
    assert _terms(client)["yoga mat"] == before
    assert client.delete(f"/api/acquisition/actions/{pk}").status_code == 404


def test_only_current_suggestions_can_be_answered(client):
    _ads(client, _line("yoga mat", 40, 0), _line("watched", 5, 0))
    terms = _terms(client)
    _answer(client, "nothing", "done", 409)
    _answer(client, terms["watched"]["key"], "done", 409)
    _answer(client, terms["yoga mat"]["key"], "delete", 400)
    for keys in (None, [], "abc", [1]):
        r = client.post("/api/acquisition/actions", json={"keys": keys, "decision": "done"})
        assert r.status_code in (400, 409)


def test_brand_words_are_saved_and_used(client):
    _ads(client, _line("acme mat", 40, 0))
    r = client.post("/api/acquisition/ads/brand", json={"words": " Acme，acme, 小米 "})
    assert r.get_json()["brand_words"] == ["acme", "小米"]
    t = _terms(client)["acme mat"]
    assert (t["verdict"], t["brand"]) == ("lower", True)
    assert client.post("/api/acquisition/ads/brand", json={"words": ["x"]}).status_code == 400


# ---- safety -----------------------------------------------------------------------
def test_a_search_never_becomes_a_formula(client):
    _ads(client, _line('=HYPERLINK("http://x","y")', 40, 0), _line("a\x07b", 41, 0))
    r = client.get("/api/acquisition/ads/export")
    page = load_workbook(io.BytesIO(r.data)).active
    assert [c.value for c in page[1]][:4] == ["判断", "搜索词", "怎么改", "建议出价"]
    cells = {page.cell(row=n, column=2).value: page.cell(row=n, column=2).data_type
             for n in (2, 3)}
    assert cells == {'=hyperlink("http://x","y")': "s", "ab": "s"}


def test_companies_are_kept_apart(client):
    _ads(client, _line("yoga mat", 40, 0))
    key = _terms(client)["yoga mat"]["key"]
    _answer(client, key, "done")
    pk = _page(client)["handled"][0]["id"]
    other = _client("b@example.com")
    page = _page(other)
    assert page["markets"] == [] and page["handled"] == [] and page["terms"] == []
    _answer(other, key, "done", 409)
    assert other.delete(f"/api/acquisition/actions/{pk}").status_code == 404
    assert other.delete("/api/acquisition/ads").get_json()["deleted"] == 0
    with db.session_scope() as s:
        assert s.query(AcqSearchTerm).count() == 3


def test_sign_in_is_required():
    anonymous = app.app.test_client()
    for method, path in (("get", "/ads"), ("post", "/ads"), ("delete", "/ads"),
                         ("get", "/ads/export"), ("post", "/ads/brand"), ("post", "/actions"),
                         ("delete", "/actions/1")):
        assert getattr(anonymous, method)("/api/acquisition" + path).status_code == 401


def test_bad_uploads_are_refused(client):
    assert client.post("/api/acquisition/ads").status_code == 400
    assert "可执行" in _upload(client, ("r.csv", b"MZ\x90\x00" + b"0" * 64), status=400)["error"]
    assert ".xlsx" in _upload(client, ("r.pdf", b"text"), status=400)["error"]


def test_broken_packs_stop_the_start(monkeypatch, tmp_path):
    acq_actions.validate_packs()
    monkeypatch.setattr(acq_costs, "PACKS_DIR", str(tmp_path))
    with pytest.raises(acq_costs.PackError):
        acq_actions.validate_packs()
