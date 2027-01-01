"""
test_discover.py — 发现新品 step 1: 候选清单 and 利润和本金.

  - The worked example of the design doc gives the same numbers here, to the cent.
  - A missing figure gives 还不知道 and is named; nothing unreadable is read as 0.
  - The answer uses the lower price, and rounding never makes an idea look better.
  - Every idea belongs to one company, and an older database file still starts.

Network-free. Run from the project root:

    .venv/bin/python -m pytest tests/test_discover.py -v
"""
import os
import sqlite3
import sys
from datetime import datetime, timedelta
from decimal import Decimal as D

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import acq_costs, db, disc_candidates  # noqa: E402
from agent_team.customers import CustomerStore  # noqa: E402
from agent_team.models import DiscCandidate  # noqa: E402

URL = "/api/acquisition/discover"
# The design doc's example: $5 goods, $1.25 freight, $4 delivery, 15% fee, $5 to keep.
FORM = {"name": "便携榨汁杯", "branded": "yes", "words": "portable blender\nmini blender",
        "price": "25", "similar_prices": ["19", "24.99", "17.5", "18", "22"],
        "product_cost": "5", "freight_cost": "1.25", "delivery_cost": "4", "fee_pct": "15",
        "keep_profit": "5", "refund_pct": "", "click_cost": "0.80", "first_batch": "300",
        "one_off_cost": "800", "lead_weeks": "12"}
ALONE = {**FORM, "similar_prices": []}


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    db.init_db(str(tmp_path / "brain.db"))
    monkeypatch.setattr(app, "CUSTOMERS", CustomerStore())
    monkeypatch.setenv("SIGNUP_ALLOWED_EMAILS", "b@example.com")


def _client(email="a@example.com"):
    client = app.app.test_client()
    r = client.post("/api/signup", json={"name": email[0], "email": email,
                                         "password": "password1"})
    assert r.status_code == 200, r.get_json()
    return client


def _add(client, form=FORM, **changes):
    r = client.post(URL, json={**form, **changes})
    assert r.status_code == 200, r.get_json()
    return r.get_json()["candidate"]


def _list(client):
    return client.get(URL).get_json()["candidates"]


def _check(**changes):
    values = disc_candidates.clean({**ALONE, **changes}, disc_candidates.pack())
    return disc_candidates.check(values, 4, lambda v: f"${v:.2f}")


# ---- the answer -----------------------------------------------------------------
def test_worked_example_at_both_prices(fresh):
    out = _add(_client())["check"]
    own, similar = out["prices"]
    assert own == {"basis": "own", "label": "你的售价", "price": 25.0, "other_costs": 14.0,
                   "kept": 11.0, "spend": 6.0, "clicks": 7.5}
    assert similar == {"basis": "similar", "label": "同类中间价", "price": 19.0,
                       "other_costs": 13.1, "kept": 5.9, "spend": 0.9, "clicks": 1.1}
    assert (out["used"], out["answer"], out["label"]) == ("similar", "no", "赚不到")
    assert out["reason"] == ("按同类中间价 US$19.00 算，每单最多花 US$0.90，只够 1.1 次点击，"
                             "少于 4 次。")


def test_worked_example_stake_and_payback():
    out = _check()
    assert out["stake"] == {"missing": [], "unit": 6.25, "goods": 1875.0, "total": 2675.0}
    assert out["recover"] == {"orders": 160, "without_ads": 73, "beyond_batch": False}
    assert (out["answer"], out["used"], out["needed_pct"]) == ("go", "own", 13.4)
    assert out["reason"] == "按你的售价 $25.00 算，每单最多花 $6.00，够 7.5 次点击。"


def test_same_costs_give_the_limit_of_the_cost_sheet():
    out = _check(refund_pct="5")
    sheet = acq_costs.limit({"price": D(25), "product_cost": D(5), "shipping_cost": D("5.25"),
                             "fee_pct": D(15), "keep_profit": D(5), "refund_pct": D(5)})
    price = out["prices"][0]
    assert [price[k] for k in ("other_costs", "kept", "spend")] == [
        sheet[k] for k in ("other_costs", "kept", "spend")] == [14.0, 9.75, 4.75]


def test_the_lower_price_is_used():
    dear = ["40", "41", "42", "43", "44"]
    assert _check(similar_prices=dear)["used"] == "own"
    assert _check(similar_prices=["25"] * 5)["used"] == "own"          # a tie
    assert _check(similar_prices=["24", "24", "1", "99", "99"])["used"] == "similar"


@pytest.mark.parametrize("changes, answer, words", [
    ({"product_cost": "20"}, "no", "不花广告费，每单也亏 $4.00"),
    ({"product_cost": "16"}, "no", "不花广告费，每单也不赚钱"),
    ({"keep_profit": "11"}, "no", "每单只剩 $11.00，不够你想留的 $11.00"),
    ({"keep_profit": "11.01"}, "no", "不够你想留的"),
    ({"click_cost": "1.50"}, "go", "够 4 次点击"),                      # exactly the rule
    ({"click_cost": "1.51"}, "no", "只够 3.9 次点击，少于 4 次"),
    ({"click_cost": ""}, "unknown", "还没填：每次点击的广告费"),
    ({"price": "", "fee_pct": ""}, "unknown", "还没填：你的售价、平台费率。"),
    ({"freight_cost": "", "click_cost": ""}, "unknown",
     "还没填：头程运费和关税、每次点击的广告费。"),
    ({"product_cost": "20", "click_cost": ""}, "no", "每单也亏"),        # already certain
])
def test_answers(changes, answer, words):
    out = _check(**changes)
    assert out["answer"] == answer and words in out["reason"], out["reason"]


def test_zero_is_a_figure_and_blank_is_not():
    out = _check(freight_cost="0", one_off_cost="0")
    assert out["answer"] == "go" and out["stake"]["total"] == 1500.0
    assert out["recover"] is None                                       # nothing to pay back
    assert _check(one_off_cost="", first_batch="")["stake"] == {
        "missing": ["首批数量", "一次性费用"]}


def test_payback_beyond_the_first_batch():
    assert _check(first_batch="159")["recover"]["beyond_batch"] is True
    assert _check(first_batch="160")["recover"]["beyond_batch"] is False
    out = _check(keep_profit="0")["recover"]
    assert (out["orders"], out["beyond_batch"]) == (None, True)


def test_rounding_never_flatters():
    for cost in ("4.99", "5.01", "5.03", "6.66"):
        for click in ("0.31", "0.77", "1.13"):
            c = disc_candidates.clean({**ALONE, "product_cost": cost, "click_cost": click,
                                       "fee_pct": "14.7", "refund_pct": "3.3"},
                                      disc_candidates.pack())
            exact = D(25) * (1 - D("3.3") / 100) - D(25) * D("14.7") / 100 - D(cost) - D("5.25") - 5
            out = _check(product_cost=cost, click_cost=click, fee_pct="14.7", refund_pct="3.3")
            shown = out["prices"][0]
            assert D(str(shown["spend"])) <= exact < D(str(shown["spend"])) + D("0.01"), c
            assert D(str(shown["clicks"])) <= exact / D(click)
            assert D(str(out["needed_pct"])) >= 100 * D(click) / exact


# ---- what the seller types --------------------------------------------------------
@pytest.mark.parametrize("changes, message", [
    ({"name": " "}, "请填写商品名称"),
    ({"name": "x" * 256}, "商品名称太长了"),
    ({"branded": ""}, "请选择用不用自己的品牌卖"),
    ({"price": "abc"}, "你的售价不是数字：abc"),
    ({"price": "0"}, "你的售价要大于 0"),
    ({"price": "6,50"}, "你的售价不是数字"),
    ({"price": True}, "你的售价不是数字"),
    ({"product_cost": "-1"}, "商品成本不能是负数"),
    ({"fee_pct": "0.15"}, "请填 15"),
    ({"fee_pct": "101"}, "平台费率不能超过 100%"),
    ({"click_cost": "0"}, "每次点击的广告费要大于 0"),
    ({"click_cost": "0.004"}, "每次点击的广告费要大于 0"),
    ({"first_batch": "1.5"}, "首批数量要填整数"),
    ({"first_batch": "0"}, "首批数量要大于 0"),
    ({"first_batch": "2000000"}, "首批数量太大了"),
    ({"lead_weeks": "105"}, "不能超过 104 周"),
    ({"similar_prices": ["19", "20", "", "", ""]}, "要填满 5 个，或者都不填"),
    ({"similar_prices": ["19", "20", "21", "22", "0"]}, "同类商品的价格要大于 0"),
    ({"similar_prices": ["19", "20", "21", "22", "x"]}, "同类商品的价格不是数字：x"),
    ({"similar_prices": "19"}, "要填满 5 个，或者都不填"),
    ({"words": "便携榨汁机"}, "美国买家会搜的英文"),
    ({"words": ",".join(f"word {n}" for n in range(9))}, "搜索词最多 8 个"),
    ({"words": "x" * 101}, "搜索词太长了"),
])
def test_bad_input_is_refused(fresh, changes, message):
    client = _client()
    r = client.post(URL, json={**FORM, **changes})
    assert r.status_code == 400 and message in r.get_json()["error"], r.get_json()
    assert _list(client) == []


def test_every_problem_is_listed_at_once(fresh):
    r = _client().post(URL, json={"price": "x", "first_batch": "y"})
    assert len(r.get_json()["errors"]) == 4
    assert _client("b@example.com").post(URL, data="[1]",
                                         content_type="application/json").status_code == 400


def test_words_are_tidied(fresh):
    saved = _add(_client(), words=" Portable  Blender，mini blender\nportable blender;USB blender ")
    assert saved["words"] == ["portable blender", "mini blender", "usb blender"]


# ---- the list -----------------------------------------------------------------------
def test_add_change_and_delete(fresh):
    client = _client()
    first = _add(client)
    assert first["branded"] is True and first["currency"] == "USD"
    assert first["similar_prices"] == [19.0, 24.99, 17.5, 18.0, 22.0]
    r = client.post(f"{URL}/{first['id']}", json={**ALONE, "branded": "no", "refund_pct": "4"})
    changed = r.get_json()["candidate"]
    assert (changed["id"], changed["branded"], changed["refund_pct"]) == (first["id"], False, 4.0)
    assert changed["similar_prices"] == [] and changed["check"]["answer"] == "go"
    assert _list(client) == [changed]
    assert client.delete(f"{URL}/{first['id']}").status_code == 200
    assert _list(client) == [] and client.delete(f"{URL}/{first['id']}").status_code == 404
    assert client.post(f"{URL}/{first['id']}", json=FORM).status_code == 404


def test_order_is_by_answer_then_newest(fresh):
    client = _client()
    for name, changes in (("a", {}), ("b", {"product_cost": "20"}), ("c", {"price": ""}),
                          ("d", {})):
        _add(client, ALONE, name=name, **changes)
    assert [c["name"] for c in _list(client)] == ["d", "a", "c", "b"]


def test_ideas_belong_to_one_company(fresh):
    mine, other = _client(), _client("b@example.com")
    idea = _add(mine)
    assert _list(other) == []
    assert other.post(f"{URL}/{idea['id']}", json=ALONE).status_code == 404
    assert other.delete(f"{URL}/{idea['id']}").status_code == 404
    assert _list(mine)[0]["check"] == idea["check"]


def test_signed_out_gets_nothing(fresh):
    client = app.app.test_client()
    assert client.get(URL).status_code == 401 and client.post(URL, json=FORM).status_code == 401
    assert client.delete(f"{URL}/1").status_code == 401
    assert client.get("/acquisition/discover").status_code == 302
    assert _client().get("/acquisition/discover").status_code == 200


def test_old_costs_are_flagged(fresh):
    client = _client()
    _add(client)
    with db.session_scope() as session:
        session.query(DiscCandidate).one().costs_at = datetime.utcnow() - timedelta(days=91)
    idea = _list(client)[0]
    assert idea["costs_stale"] is True and idea["costs_age_days"] == 91


def test_the_date_follows_the_business_timezone(fresh, monkeypatch):
    monkeypatch.setenv("APP_TIMEZONE", "Asia/Shanghai")
    client = _client()
    _add(client)
    with db.session_scope() as session:
        session.query(DiscCandidate).one().costs_at = datetime(2026, 12, 23, 17, 0)
    assert _list(client)[0]["costs_at"] == "2026-12-24"


def test_an_idea_stays_out_of_the_cost_sheet(fresh):
    client = _client()
    _add(client)
    assert client.get("/api/acquisition").get_json()["products"] == []


# ---- settings and storage --------------------------------------------------------------
@pytest.mark.parametrize("old, new", [
    ("platform: amazon", "platform: ebay"), ("currency: USD", "currency: XXX"),
    ("similar_prices: 5", "similar_prices: 4"), ("  min_clicks: 4", "  other: 1")])
def test_broken_pack_stops_the_start(monkeypatch, tmp_path, old, new):
    disc_candidates.validate_pack()
    for name in ("discover", "cost_sheet"):
        with open(os.path.join(acq_costs.PACKS_DIR, name + ".yaml"), encoding="utf-8") as fh:
            text = fh.read()
        assert name != "discover" or old in text
        (tmp_path / f"{name}.yaml").write_text(
            text.replace(old, new) if name == "discover" else text, encoding="utf-8")
    monkeypatch.setattr(acq_costs, "PACKS_DIR", str(tmp_path))
    with pytest.raises(acq_costs.PackError):
        disc_candidates.validate_pack()


def test_a_database_from_before_this_feature_still_starts(tmp_path, monkeypatch):
    path = str(tmp_path / "brain.db")
    db.init_db(path)
    monkeypatch.setattr(app, "CUSTOMERS", CustomerStore())
    _client()
    db.init_db(str(tmp_path / "other.db"))               # lets go of the first file
    tables = ("disc_market_rows", "disc_forecasts", "disc_trend_points", "disc_candidates")
    with sqlite3.connect(path) as conn:
        for table in tables:
            conn.execute(f"DROP TABLE {table}")
    db.init_db(path)
    client = app.app.test_client()
    assert client.post("/api/login", json={"email": "a@example.com",
                                           "password": "password1"}).status_code == 200
    assert _add(client)["check"]["stake"]["total"] == 2675.0
    with sqlite3.connect(path) as conn:
        found = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
    assert set(tables) <= found


def test_the_page_is_there_without_any_product():
    def read(name):
        with open(os.path.join(ROOT, "frontend/js", name), encoding="utf-8") as fh:
            return fh.read()
    assert '["/acquisition/discover", "发现新品"]' in read("shell.js")
    # Drawn for its address alone, whatever the shop holds.
    assert 'const discover = tab === "discover" ? discoverCard(' in read("views/acquisition.js")


def test_the_answer_uses_no_model(fresh, monkeypatch):
    def refuse(*_args, **_kwargs):
        raise AssertionError("a model was asked")
    monkeypatch.setattr("agent_team.providers.ModelRouter.__init__", refuse)
    client = _client()
    _add(client)
    assert _list(client)[0]["check"]["answer"] == "no"
