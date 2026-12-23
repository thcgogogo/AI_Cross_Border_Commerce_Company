"""
test_discover_test_sale.py — 发现新品 step 6: 试卖和交接.

  - The approved cases for the $25 product: no order in 40 clicks is 停; of 104 clicks, 13 orders
    are 补货, 2 are 停, and anything between is 继续. Nothing is judged at any other count.
  - The click counts are set before the money is spent and stay; the result uses what the clicks
    really cost, and waits until Amazon has added late orders.
  - Clicks that another product may have had do not count.
  - 交接: the costs arrive unchanged in 产品成本表, and never over what is there.

Ad files are made up. Network-free. Run from the project root:

    .venv/bin/python -m pytest tests/test_discover_test_sale.py -v
"""
import csv
import io
import os
import sys
from datetime import date, datetime, timedelta
from decimal import Decimal as D
from math import ceil, comb

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import acq_costs, db, disc_candidates, disc_test  # noqa: E402
from agent_team import disc_test_engine as engine  # noqa: E402
from agent_team.models import AcqProduct, AcqSearchTerm, DiscCandidate, Run  # noqa: E402
from tests.test_discover_market import IDEA, URL, _add, _check, _ok  # noqa: E402
from tests.test_discover_trends import TODAY, _client, fresh  # noqa: E402,F401

RULES = disc_test.pack()["rules"]
ASIN, OTHER = "B0TEST0001", "B0TEST0002"
START = date(2026, 12, 1)
KEPT, LIMIT, CLICK = D(11), D(6), D("0.80")        # the $25 product
ADS = ["Date", "Currency", "Campaign Name", "Ad Group Name", "Targeting", "Match Type",
       "Customer Search Term", "Clicks", "Spend", "7 Day Total Orders"]
PRODUCTS = ["Start Date", "End Date", "Campaign Name", "Ad Group Name", "Advertised ASIN",
            "Advertised SKU", "Clicks"]


def _csv(header, rows):
    out = io.StringIO()
    csv.writer(out).writerows([header, *rows])
    return out.getvalue().encode()


def _ads(days, group="new", first=START, cpc="0.80", currency="USD"):
    """A search term report: one line per (clicks, orders), day after day from `first`."""
    return _csv(ADS, [[(first + timedelta(days=i)).isoformat(), currency, "C", group, "blender",
                       "broad", "portable blender", clicks, clicks * D(cpc), orders]
                      for i, (clicks, orders) in enumerate(days) if clicks])


def _sold(*items, first=START, last=TODAY):
    """An advertised product report: (ad group, ASIN) with clicks."""
    return _csv(PRODUCTS, [[first.isoformat(), last.isoformat(), "C", group, asin, "S", 5]
                           for group, asin in items])


def _upload(client, *files, saved=None):
    data = {"files": [(io.BytesIO(raw), f"r{i}.csv") for i, raw in enumerate(files)],
            "currency": "USD"}
    if saved:
        data["saved_on"] = [saved if isinstance(saved, str) else saved.isoformat()] * len(files)
    return _ok(client.post("/api/acquisition/ads", data=data, content_type="multipart/form-data"))


def _start(client, idea, asin=ASIN, start=START, status=200):
    out = _ok(client.post(f"{URL}/{idea['id']}/test", json={
        "product_id": asin, "start": start if isinstance(start, str) else start.isoformat()}), status)
    return out["candidate"] if status == 200 else out["error"]


def _listed(client, idea):
    return next(c for c in client.get(URL).get_json()["candidates"] if c["id"] == idea["id"])


def _tested(client, days, saved=TODAY, **changes):
    """An idea on test sale whose ads went like this."""
    idea = _start(client, _add(client, **changes))
    _upload(client, _ads(days), _sold(("new", ASIN)), saved=saved)
    return _listed(client, idea)


# ---- when it is judged ---------------------------------------------------------------------
def test_worked_example():
    assert engine.plan(KEPT, CLICK, RULES) == {
        "needed_pct": 7.3, "first": 40, "first_cost": 32.0, "second": 104, "second_cost": 83.2,
        "worse": 2, "better": 13}


def _tail(k, n, p):
    """k orders or more."""
    return sum(comb(n, i) * p ** i * (1 - p) ** (n - i) for i in range(k, n + 1))


@pytest.mark.parametrize("kept, click", [("11", "0.80"), ("5", "1"), ("30", "0.5"), ("8", "2.5")])
def test_the_two_points_are_exact(kept, click):
    needed = D(click) / D(kept)
    p = float(needed)
    plan = engine.plan(D(kept), D(click), RULES)
    first, second, worse, better = (plan[k] for k in ("first", "second", "worse", "better"))
    assert (1 - p) ** first <= .05 < (1 - p) ** (first - 1)
    assert _tail(better, second, p) <= .05 < _tail(better - 1, second, p)
    assert 1 - _tail(worse + 1, second, p) <= .05 < 1 - _tail(worse + 2, second, p)
    good = min(ceil(needed * 200 / D("0.5")) * .005, 1)         # twice as many, rounded up
    assert _tail(better, second, good) >= .8 and second > first


def test_a_good_product_is_rarely_stopped():
    """15% of clicks buy: stopped by mistake about once in 700 tests, proven in four of five.
    A product that only breaks even is told to restock less than once in 20."""
    good, even = .15, .8 / 11
    stopped = (1 - good) ** 40 + sum(
        comb(40, i) * good ** i * (1 - good) ** (40 - i) * (1 - _tail(3 - i, 64, good))
        for i in (1, 2))
    assert 600 < 1 / stopped < 750
    assert _tail(13, 104, good) == pytest.approx(.80, abs=.005) and _tail(13, 104, even) < .05


def _judge(days, today=TODAY, cpc=CLICK, open_from=None, limit=LIMIT):
    rows = [{"day": START + timedelta(days=i), "clicks": c, "orders": o, "spend": c * cpc,
             "complete": open_from is None or i < open_from} for i, (c, o) in enumerate(days)]
    return engine.judge(rows, 40, 104, KEPT, limit, CLICK, 7, today, RULES, lambda v: f"${v:.2f}")


@pytest.mark.parametrize("days, answer, title, says", [
    ([], "unknown", "试卖中", "还没有广告数据"),
    ([(39, 0)], "unknown", "试卖中", "到 40 次点击时第一次判断"),
    ([(20, 0), (20, 0)], "no", "停", "40 次点击，一单都没有，花了 $32.00"),
    ([(40, 1)], "unknown", "试卖中", "到 104 次点击时再判断"),
    ([(40, 1), (63, 12)], "unknown", "试卖中", "到 104 次点击时再判断"),
    ([(40, 1), (64, 12)], "go", "补货", "带来 13 单（12.5%），明显高于保本要的 7.3%"),
    ([(40, 1), (64, 11)], "unknown", "继续", "还看不出能不能赚钱"),
    ([(40, 1), (64, 2)], "unknown", "继续", "还看不出能不能赚钱"),
    ([(40, 1), (64, 1)], "no", "停", "带来 2 单（1.9%），明显低于保本要的 7.3%"),
    ([(150, 0)], "no", "停", "150 次点击，一单都没有"),
    ([(150, 30)], "go", "补货", "150 次点击带来 30 单")])
def test_answers(days, answer, title, says):
    out = _judge(days)
    assert (out["answer"], out["title"]) == (answer, title) and says in out["reason"]
    assert out["over"] is (title in ("停", "补货", "继续"))


def test_nothing_after_a_point_changes_it():
    late = [(30, 9)] * 5
    assert _judge([(40, 0), *late])["title"] == "停"
    assert _judge([(40, 1), (64, 1), *late])["title"] == "停"
    done = _judge([(40, 1), (64, 5), *late])
    assert done["title"] == "继续" and "到 2026-12-02" in done["reason"] and done["clicks"] == 254


def test_what_clicks_really_cost_decides():
    assert _judge([(40, 0)], cpc=D("0.40"))["title"] == "试卖中"       # 3.6% breaks even
    assert _judge([(40, 1), (64, 12)], cpc=D("1.20"))["title"] == "继续"          # 10.9%
    assert _judge([(40, 1), (64, 12)], cpc=D(0))["title"] == "补货"    # no cost in the file
    assert _judge([(40, 1), (64, 1)], cpc=D(12))["title"] == "停"      # a click costs an order
    dear = _judge([(40, 1), (64, 12)])["reason"]
    assert "每单花了 $6.40 广告费，超过了上限 $6.00" in dear
    assert "上限" not in _judge([(40, 1), (64, 20)])["reason"]


def test_a_profit_that_cannot_be_kept_is_said(fresh):  # noqa: F811
    client = _client()
    idea = _tested(client, [(40, 1), (64, 12)], keep_profit="12")
    assert idea["test"]["title"] == "补货" and "超过了上限 US$0.00" in idea["test"]["reason"]
    assert idea["verdict"]["label"] == "赚不到"
    assert idea["verdict"]["reasons"][-1] == idea["test"]["reason"]


def test_late_orders_are_waited_for():
    out = _judge([(40, 0)], today=date(2026, 12, 3), open_from=0)
    assert out["title"] == "试卖中" and not out["over"]
    assert "先暂停" in out["reason"] and "请在 2026-12-09 或以后重新下载" in out["reason"]
    assert "现在请重新下载" in _judge([(40, 0)], open_from=0)["reason"]
    # An order is an order: no reason to stop the ads at the first point.
    assert "先暂停" not in _judge([(40, 1)], open_from=0)["reason"]
    late = _judge([(40, 1), (64, 12)], open_from=1)
    assert late["title"] == "试卖中" and "点击已经够判断了" in late["reason"]


# ---- the plan of an idea ---------------------------------------------------------------------
def test_the_plan_is_there_before_any_money(fresh):  # noqa: F811
    client = _client()
    test = _add(client)["test"]
    assert (test["started"], test["title"], test["held_back"]) == (False, "还没开始", None)
    assert (test["plan"]["first"], test["plan"]["second"], test["today"]) == (
        40, 104, TODAY.isoformat())


@pytest.mark.parametrize("changes, says", [
    ({"click_cost": ""}, "还没填：每次点击的广告费"), ({"price": ""}, "还没填：你的售价"),
    ({"price": "12"}, "不花广告费每单也不赚钱"), ({"click_cost": "11"}, "比一单赚的还多")])
def test_no_plan_without_a_profit(fresh, changes, says):  # noqa: F811
    client = _client()
    idea = _add(client, **changes)
    assert idea["test"]["plan"] is None and says in idea["test"]["held_back"]
    assert says in _start(client, idea, status=400)
    assert _listed(client, idea)["test"]["started"] is False


def test_the_sellers_own_price_counts(fresh):  # noqa: F811
    client = _client()
    idea = _add(client, similar_prices=["22"] * 5)
    assert idea["check"]["used"] == "similar" and idea["test"]["plan"]["needed_pct"] == 7.3


def test_the_click_counts_stay_as_set(fresh):  # noqa: F811
    client = _client()
    idea = _start(client, _add(client))
    changed = _ok(client.post(f"{URL}/{idea['id']}", json={**IDEA, "product_cost": "8"}))["candidate"]
    plan = changed["test"]["plan"]
    assert (plan["first"], plan["second"], plan["needed_pct"]) == (40, 104, 10.0)
    assert _start(client, idea)["test"]["plan"]["first"] == 40          # saved again, same test
    again = _start(client, idea, start=START + timedelta(days=1))
    assert again["test"]["plan"]["first"] == 29                         # a new test
    blank = _ok(client.post(f"{URL}/{idea['id']}", json={**IDEA, "price": ""}))["candidate"]
    assert blank["test"]["started"] and "成本没有填全" in blank["test"]["reason"]
    assert blank["verdict"]["label"] == "试卖中"


@pytest.mark.parametrize("asin, start, says", [
    ("", START, "请填写 ASIN"), ("B0123", START, "ASIN 的格式不对"), (ASIN, "", "请选择广告从哪天开始"),
    (ASIN, "12/1", "请选择广告从哪天开始"), (ASIN, date(2062, 12, 1), "离今天太远了")])
def test_strange_input_is_refused(fresh, asin, start, says):  # noqa: F811
    client = _client()
    idea = _add(client)
    assert says in _start(client, idea, asin, start, 400)
    assert _listed(client, idea) == idea


def test_one_product_one_test(fresh):  # noqa: F811
    client = _client()
    one, two = _add(client), _add(client, name="Second")
    assert _start(client, one, " b0test0001 ")["test"]["product_id"] == ASIN
    assert "「Portable blender」已经用了这个 ASIN" in _start(client, two, status=400)
    assert _listed(client, two)["test"]["product_id"] is None
    _start(client, two, OTHER)
    cleared = _ok(client.delete(f"{URL}/{one['id']}/test"))["candidate"]
    assert cleared["test"] == one["test"] and cleared["verdict"] == one["verdict"]
    _start(client, two)
    with db.session_scope() as session:
        assert session.get(DiscCandidate, one["id"]).test_json is None


# ---- from the ad reports ------------------------------------------------------------------------
@pytest.mark.parametrize("days, label", [
    ([(20, 0), (20, 0)], "停"), ([(40, 1), (64, 12)], "补货"), ([(40, 1), (64, 5)], "继续"),
    ([(30, 2)], "试卖中")])
def test_the_reports_give_the_answer(fresh, days, label):  # noqa: F811
    client = _client()
    idea = _tested(client, days)
    assert idea["test"]["title"] == idea["verdict"]["label"] == label
    assert (idea["test"]["clicks"], idea["test"]["orders"]) == tuple(map(sum, zip(*days)))
    assert idea["test"]["spend"] == pytest.approx(idea["test"]["clicks"] * .8)
    assert idea["verdict"]["reasons"][0] == idea["test"]["reason"]
    with db.session_scope() as session:
        assert session.query(Run).count() == 0


def test_only_this_product_from_its_first_day(fresh):  # noqa: F811
    client = _client()
    idea = _start(client, _add(client))
    _upload(client, _ads([(50, 5), (10, 1)], first=START - timedelta(days=1)),
            _ads([(30, 9)], group="mixed"), _ads([(70, 9)], group="other"),
            _ads([(60, 9)], group="new", currency="CAD"),
            _sold(("new", ASIN), ("mixed", ASIN), ("mixed", OTHER), ("other", OTHER),
                  last=TODAY - timedelta(days=1)), saved=TODAY)
    test = _listed(client, idea)["test"]
    assert (test["clicks"], test["orders"], test["shared"]) == (10, 1, 30)
    _upload(client, _sold(("new", OTHER)))
    test = _listed(client, idea)["test"]                    # the newest report says what it sells
    assert (test["clicks"], test["shared"]) == (0, 30)


def test_without_the_products_nothing_counts(fresh):  # noqa: F811
    client = _client()
    idea = _start(client, _add(client))
    _upload(client, _ads([(50, 0)]), saved=TODAY)
    test = _listed(client, idea)["test"]
    assert test["clicks"] == 0 and "「推广的商品报告」要一起上传" in test["reason"]
    _upload(client, _sold(("new", ASIN)), saved=TODAY)
    assert _listed(client, idea)["test"]["title"] == "停"


def test_a_paused_ad_is_judged_from_a_file_saved_later(fresh):  # noqa: F811
    """Once the ads stop, no file has a later day in it: the day it was saved has to do."""
    client = _client()
    days, last = [(20, 0), (20, 0)], START + timedelta(days=1)
    for saved, title in ((None, "试卖中"), (last + timedelta(days=7), "试卖中"),
                         (last + timedelta(days=8), "停"), ("2099-01-01", "停"), ("soon", "试卖中")):
        assert _tested(client, days, saved)["test"]["title"] == title, saved
        for c in client.get(URL).get_json()["candidates"]:
            _ok(client.delete(f"{URL}/{c['id']}"))
    # A late order in that file keeps the test going.
    assert _tested(client, [(20, 0), (20, 1)])["test"]["title"] == "试卖中"


def test_a_day_is_complete_only_for_its_own_file(fresh):  # noqa: F811
    client = _client()
    idea = _start(client, _add(client))
    _upload(client, _ads([(20, 0), (20, 0)]), _sold(("new", ASIN)), saved=START + timedelta(days=2))
    _upload(client, _ads([(5, 0)], first=START + timedelta(days=10)), saved=TODAY)
    test = _listed(client, idea)["test"]
    assert test["title"] == "试卖中" and "先暂停" in test["reason"] and test["clicks"] == 45


def test_the_day_a_file_was_saved_changes_nothing_else(fresh):  # noqa: F811
    client = _client()
    _tested(client, [(20, 0), (20, 0)], saved=None)
    before = client.get("/api/acquisition/ads").get_json()
    _upload(client, _ads([(20, 0), (20, 0)]), _sold(("new", ASIN)), saved=TODAY)
    assert client.get("/api/acquisition/ads").get_json() == before


# ---- what it does to the answer of the idea ---------------------------------------------------
@pytest.mark.parametrize("demand, allowed, test, answer, label", [
    ("go", "go", "go", "restock", "T-T"), ("go", "papers", "go", "restock", "T-T"),
    ("unknown", "go", "unknown", "testing", "T-T"), ("go", "go", "no", "no", "T-T"),
    ("no", "go", "go", "no", "T-D"), ("go", "no", "unknown", "no", "T-R")])
def test_it_joins_the_other_checks(demand, allowed, test, answer, label):
    out = disc_candidates.verdict(_check("go", "P"), _check(demand, "D"), _check(allowed, "R"),
                                  None, _check(test, "T"))
    assert (out["answer"], out["label"]) == (answer, label) and "T" in out["reasons"]


def test_rules_are_asked_before_a_restock():
    out = disc_candidates.verdict(_check("go", "P"), _check("go", "D"),
                                  _check("unknown", "R", started=False), None, _check("go", "T"))
    assert out["answer"] == "restock" and "能不能卖" in out["reasons"][-1]


# ---- 交接 ------------------------------------------------------------------------------------------
def _sheet(client):
    return client.get("/api/acquisition").get_json()["products"]


def test_costs_arrive_unchanged(fresh):  # noqa: F811
    client = _client()
    idea = _start(client, _add(client, refund_pct="3", similar_prices=["20"] * 5))
    assert idea["test"]["in_sheet"] is False
    filled = datetime(2026, 11, 1, 8)
    with db.session_scope() as session:
        session.get(DiscCandidate, idea["id"]).costs_at = filled
    moved = _ok(client.post(f"{URL}/{idea['id']}/costs"))["candidate"]
    assert moved["test"]["in_sheet"] is True
    (p,) = _sheet(client)
    assert {k: p[k] for k in ("platform", "product_id", "sku", "name", "currency", "price",
                              "product_cost", "shipping_cost", "fee_pct", "keep_profit",
                              "refund_pct", "stock")} == {
        "platform": "amazon", "product_id": ASIN, "sku": "", "name": "Portable blender",
        "currency": "USD", "price": 25.0, "product_cost": 5.0, "shipping_cost": 5.25,
        "fee_pct": 15.0, "keep_profit": 5.0, "refund_pct": 3.0, "stock": None}
    assert p["costs_at"] == filled.isoformat()                      # not newer than they are
    own = next(x for x in moved["check"]["prices"] if x["basis"] == "own")
    assert (p["limit"]["kept"], p["limit"]["spend"]) == (own["kept"], own["spend"])


def test_the_sheet_is_never_overwritten(fresh):  # noqa: F811
    client = _client()
    idea = _start(client, _add(client))
    _ok(client.post("/api/acquisition/products", json={
        "platform": "amazon", "product_id": ASIN, "sku": "RED", "currency": "USD", "price": "30"}))
    assert _listed(client, idea)["test"]["in_sheet"] is True
    assert "已经在产品成本表里" in _ok(client.post(f"{URL}/{idea['id']}/costs"), 409)["error"]
    assert [p["price"] for p in _sheet(client)] == [30.0]
    _ok(client.delete(f"/api/acquisition/products/{_sheet(client)[0]['id']}"))
    _ok(client.post(f"{URL}/{idea['id']}/costs"))
    assert [p["price"] for p in _sheet(client)] == [25.0]


def test_a_cost_that_is_missing_stays_missing(fresh):  # noqa: F811
    client = _client()
    idea = _add(client)
    assert "先填好 ASIN" in _ok(client.post(f"{URL}/{idea['id']}/costs"), 400)["error"]
    _start(client, idea)
    _ok(client.post(f"{URL}/{idea['id']}", json={**IDEA, "delivery_cost": ""}))
    _ok(client.post(f"{URL}/{idea['id']}/costs"))
    assert _sheet(client)[0]["shipping_cost"] is None


# ---- access and settings ------------------------------------------------------------------------------
def test_tests_belong_to_one_company(fresh):  # noqa: F811
    mine, other = _client(), _client("b@example.com")
    idea = _tested(mine, [(40, 0)])
    _start(other, idea, status=404)
    _ok(other.delete(f"{URL}/{idea['id']}/test"), 404)
    _ok(other.post(f"{URL}/{idea['id']}/costs"), 404)
    theirs = _start(other, _add(other))                    # the same ASIN, another company
    assert theirs["test"]["clicks"] == 0 and _listed(mine, idea) == idea
    nobody = app.app.test_client()
    assert nobody.post(f"{URL}/{idea['id']}/test", json={}).status_code == 401
    assert nobody.delete(f"{URL}/{idea['id']}/test").status_code == 401
    assert nobody.post(f"{URL}/{idea['id']}/costs").status_code == 401


def test_deleting_an_idea_keeps_the_reports_and_the_sheet(fresh):  # noqa: F811
    client = _client()
    idea = _tested(client, [(40, 0)])
    _ok(client.post(f"{URL}/{idea['id']}/costs"))
    _ok(client.delete(f"{URL}/{idea['id']}"))
    with db.session_scope() as session:
        assert session.query(AcqProduct).count() == 1
        assert session.query(AcqSearchTerm).count() == 2


@pytest.mark.parametrize("old, new", [
    ("chance: 0.05", "chance: 5"), ("power: 0.8", "other: 0.8"), ("good_times: 2", "good_times: 1"),
    ("rules:", "rule:")])
def test_broken_pack_stops_the_start(monkeypatch, tmp_path, old, new):
    disc_test.validate_pack()
    with open(os.path.join(acq_costs.PACKS_DIR, "discover_test.yaml"), encoding="utf-8") as fh:
        text = fh.read()
    assert old in text
    (tmp_path / "discover_test.yaml").write_text(text.replace(old, new, 1), encoding="utf-8")
    monkeypatch.setattr(acq_costs, "PACKS_DIR", str(tmp_path))
    with pytest.raises(acq_costs.PackError):
        disc_test.validate_pack()
