"""
test_acquisition_creators.py — AI 获客 step 5: 达人利润榜.

  - The worked example of the design doc gives the same profits and verdicts here.
  - A simulated shop with planted problems: how many are found, how many false alarms.
  - Affiliate order files: English and Chinese columns; all or nothing; IDs Excel rounded,
    unclear rates, dates and amounts are refused; the buyer's columns are never kept.
  - Files overlap and arrive in any order: the line that is further along always wins.
  - Only settled orders decide; a cancelled order costs nothing; an unknown status waits.
  - Samples, answers, 本周行动 across both platforms, 效果追踪 and the creator share.
  - Every row belongs to one company.

Network-free, no model. Run from the project root:

    .venv/bin/python -m pytest tests/test_acquisition_creators.py -v
"""
import csv
import io
import itertools
import os
import random
import sys
from datetime import datetime, timedelta
from decimal import Decimal as D

import pytest
from openpyxl import Workbook, load_workbook

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import (acq_actions, acq_costs, acq_creators, acq_imports, db,  # noqa: E402
                        operator_items)
from agent_team import acq_tiktok_engine as engine  # noqa: E402
from agent_team.customers import CustomerStore  # noqa: E402
from agent_team.models import AcqAction, AcqCreator, AcqCreatorOrder  # noqa: E402

RULES = acq_imports.orders_pack()["rules"]
TODAY = operator_items.business_today()
ITEM = "1729384756012345678"
SKU = "1729384756099999111"
# The design doc's example: $25 price, $14 of other costs, $5 to keep.
PRODUCT = {"platform": "tiktok", "product_id": ITEM, "name": "瑜伽垫", "currency": "USD",
           "price": "25", "product_cost": "6", "shipping_cost": "4.25", "fee_pct": "15",
           "keep_profit": "5", "stock": "50"}
COLUMNS = ["Order ID", "SKU ID", "SKU", "Creator Username", "Product ID", "Product Name",
           "Price", "Quantity", "Refunded Quantity", "Order Settlement Status", "Order Status",
           "Content Type", "Content ID", "Commission Rate", "Actual Commission", "Currency",
           "Time Created", "Buyer Username"]
_ids = itertools.count(576461413038000001)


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


def _product(client, **change):
    r = client.post("/api/acquisition/products", json={**PRODUCT, **change})
    assert r.status_code == 200, r.get_json()
    return r.get_json()["product"]["id"]


def _order(creator, *, rate="15%", quantity=1, refunded=0, status="Settled", ago=40, order=None,
           price="25.00", paid="", placed="Completed", item=ITEM, sku=SKU, currency="USD"):
    """One line of the file; `ago` is how many days ago the order was placed."""
    day = (TODAY - timedelta(days=ago)).isoformat()
    return dict(zip(COLUMNS, [
        str(order or next(_ids)), sku, "Blue", creator, item, "Yoga mat", price, quantity,
        refunded, status, placed, "Video", "7300000000000000001", rate, paid, currency,
        f"{day} 10:11:12", "secret_buyer"]))


def _orders(creator, count, refunded=0, **kw):
    """`count` settled orders of one item, `refunded` of them sent back."""
    return [_order(creator, **kw) for _ in range(count - refunded)] + [
        _order(creator, refunded=1, status="Ineligible", **kw) for _ in range(refunded)]


def _new():
    """An order of yesterday, so that the shop's data is up to date."""
    return [_order("zoe", ago=1, status="Pending")]


def _csv(rows, columns=COLUMNS, encoding="utf-8", end="\n"):
    out = io.StringIO()
    writer = csv.writer(out, lineterminator=end)
    writer.writerows([columns, *([r.get(c, "") for c in columns] for r in rows)])
    return out.getvalue().encode(encoding)


def _upload(client, *files, currency="", status=200):
    r = client.post("/api/acquisition/creators", data={
        "currency": currency, "files": [(io.BytesIO(raw), name) for name, raw in files]})
    assert r.status_code == status, r.get_json()
    return r.get_json()


def _send(client, rows, **kw):
    return _upload(client, ("orders.csv", _csv(rows)), **kw)


def _sample(client, creator, samples, product=None, status=200):
    product = product or client.get("/api/acquisition").get_json()["products"][0]["id"]
    r = client.post("/api/acquisition/creators/samples", json={
        "creator": creator, "product": product, "samples": samples})
    assert r.status_code == status, r.get_json()
    return r.get_json()


def _page(client):
    r = client.get("/api/acquisition/creators")
    assert r.status_code == 200
    return r.get_json()


def _found(client):
    page = _page(client)
    return {c["creator"]: c for c in page["creators"] + page["few"]}


def _overview(client):
    return client.get("/api/acquisition").get_json()


def _answer(client, key, decision="done", status=200):
    r = client.post("/api/acquisition/actions", json={"keys": [key], "decision": decision})
    assert r.status_code == status, r.get_json()


def _on(monkeypatch, day):
    """Work as if today were `day`."""
    monkeypatch.setattr(operator_items, "business_today", lambda *a, **k: day)


# ---- the worked example --------------------------------------------------------------
def test_worked_example(client):
    _send(client, _orders("anna", 60, 3) + _orders("bella", 90, 22, rate="20%")
          + _orders("cleo", 6))
    for creator, samples in (("anna", 2), ("bella", 6), ("cleo", 1)):
        _sample(client, creator, samples)
    page = _page(client)
    assert [(c["creator"], c["sales"], c["orders"], c["refunded"], c["commission_pct"],
             c["samples"], c["profit"], c["label"]) for c in page["creators"] + page["few"]] == [
        ("anna", 1500, 60, 3, 15, 2, 343.25, "加大合作"),
        ("bella", 2250, 90, 22, 20, 6, 16, "查退款"),
        ("cleo", 150, 6, 0, 15, 1, 29.5, "数据不足")]
    bella = _found(client)["bella"]
    assert "US$3.96" in bella["why"] and "22" in bella["why"]      # under $4 at no commission
    assert bella["cost"] == 14 and bella["keep"] == 5
    assert page["few_count"] == 1 and "10" in page["few"][0]["why"]


def _totals(orders, refunded=0, rate="0.15", samples=0, price="25", other="14", keep="5"):
    lines = [{"order_id": i, "quantity": 1, "refunded_quantity": int(i < refunded),
              "price": D(price), "other": D(other), "keep": D(keep), "commission_amount": None,
              "commission_pct": D(rate) * 100} for i in range(orders)]
    return engine.add_up(lines, samples, D(other))


def _judged(*args, any_orders=True, **kw):
    return engine.judge(_totals(*args, **kw), RULES, lambda v: f"${v:.2f}", any_orders=any_orders)


@pytest.mark.parametrize("orders, kw, verdict, rate", [
    (60, {}, "creator_more", D("24.0")),                   # the limit of the cost sheet
    (60, {"rate": "0.24"}, "creator_more", D("24.0")),     # exactly the profit to keep
    (60, {"rate": "0.25"}, "creator_cut", D("24.0")),
    (100, {"refunded": 20}, "creator_cut", D("5.0")),
    (100, {"refunded": 30}, "creator_refunds", None),
    (30, {"refunded": 30}, "creator_refunds", None),       # not one item was kept
    (12, {"samples": 8}, "creator_pause", None),           # the samples ate it
    (60, {"other": "22"}, "creator_pause", None),          # the product has no room at all
    (12, {"refunded": 2}, "creator_watch", None),          # two of twelve can be bad luck
    (9, {}, "creator_few", None)])
def test_verdicts(orders, kw, verdict, rate):
    out = _judged(orders, **kw)
    assert (out["verdict"], out["rate"]) == (verdict, rate)
    assert out["why"] and (out["how"] or verdict in ("creator_watch", "creator_few"))


def test_the_new_rate_really_keeps_the_profit():
    """At the rate the page shows the creator reaches the profit to keep, and just above it
    not any more."""
    rnd, checked = random.Random(5), 0
    for _ in range(400):
        kw = {"orders": rnd.randint(10, 200), "samples": rnd.randint(0, 5),
              "price": str(rnd.randint(15, 60))}
        kw["refunded"] = rnd.randint(0, kw["orders"] // 5)
        out = _judged(rate=str(rnd.randint(5, 60) / 100), **kw)
        if out["verdict"] == "creator_cut":
            at = _totals(rate=str(out["rate"] / 100), **kw)
            above = _totals(rate=str(out["rate"] / 100 + D("0.001")), **kw)
            assert at["profit"] >= at["target"] and above["profit"] < above["target"]
            checked += 1
    assert checked > 50


def test_samples_without_one_order():
    assert _judged(0, samples=3, any_orders=False)["verdict"] == "creator_pause"
    assert _judged(0, samples=2, any_orders=False)["verdict"] == "creator_few"
    assert _judged(0, samples=3, any_orders=True)["verdict"] == "creator_few"    # not settled yet


# ---- a simulated shop ------------------------------------------------------------------
def test_planted_problems_are_found_without_false_alarms(client):
    """40 creators. The planted ones earn too little by plan; the healthy ones would reach
    the profit to keep at their real refund rate, however unlucky these orders were."""
    planted = {"high": (120, .03, "30%", "creator_cut"), "back": (120, .35, "15%", "creator_refunds"),
               "loss": (80, .45, "20%", "creator_refunds")}
    found = alarms = blamed = 0
    for seed in range(3):
        rnd, rows, want = random.Random(seed), [], {}
        for kind, (orders, chance, rate, verdict) in planted.items():
            for n in range(3):
                name = f"{kind}{seed}{n}"
                want[name] = verdict
                rows += [r for _ in range(orders) for r in _orders(
                    name, 1, int(rnd.random() < chance), rate=rate)]
        for n in range(31):
            rows += [r for _ in range(rnd.randint(10, 150)) for r in _orders(
                f"good{seed}{n}", 1, int(rnd.random() < .04), rate="15%")]
        client.delete("/api/acquisition/creators")
        _send(client, rows)
        got = {name: c["verdict"] for name, c in _found(client).items()}
        found += sum(got[name] == verdict for name, verdict in want.items())
        bad = [v for name, v in got.items() if name not in want
               and v not in ("creator_more", "creator_watch")]
        alarms += len(bad)
        blamed += sum(v == "creator_pause" for v in bad)
    assert found == 27 and alarms <= 4 and blamed == 0, (found, alarms, blamed)


# ---- reading the file --------------------------------------------------------------------
CHINESE = {"Order ID": "订单 ID", "SKU ID": "SKU ID", "Creator Username": "达人用户名",
           "Product ID": "商品 ID", "Price": "价格", "Quantity": "数量",
           "Refunded Quantity": "退款数量", "Order Settlement Status": "结算状态",
           "Commission Rate": "佣金比例", "Actual Commission": "实际佣金", "Currency": "币种",
           "Time Created": "创建时间"}


def _workbook(columns, rows):
    book = Workbook()
    for row in [columns, *([r[c] for c in columns] for r in rows)]:
        book.active.append(row)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


@pytest.mark.parametrize("raw, name", [
    (lambda rows: _csv(rows, end="\r\n"), "a.csv"),
    (lambda rows: _workbook(COLUMNS, rows), "a.xlsx"),
    (lambda rows: _csv([{CHINESE[k]: v for k, v in {**r, "Order Settlement Status": "已结算"}
                         .items() if k in CHINESE} for r in rows], list(CHINESE.values()),
                       "gb18030"), "a.csv")])
def test_files_are_read(client, raw, name):
    rows = _orders("@Anna.Lee", 12, rate="15.00%", price="$25.00")
    out = _upload(client, (name, raw(rows)))
    assert (out["orders"], out["creators"], out["unpaid"]) == (12, 1, 0)
    anna = _found(client)["anna.lee"]
    assert (anna["sales"], anna["commission"], anna["verdict"]) == (300, 45, "creator_more")


def test_the_buyer_is_never_kept(client):
    _send(client, _orders("anna", 2))
    with db.session_scope() as session:
        for row in session.query(AcqCreatorOrder):
            assert "secret_buyer" not in str(vars(row))


def test_a_second_line_that_explains_the_columns_and_totals_are_skipped(client):
    explained = {**{c: "Platform unique ID." for c in COLUMNS}}
    total = {**{c: "" for c in COLUMNS}, "Order ID": "Total", "Price": "999"}
    out = _send(client, [explained, *_orders("anna", 3), total])
    assert out["orders"] == 3


@pytest.mark.parametrize("change, message", [
    ({"Quantity": "0"}, "数量"), ({"Quantity": "1.5"}, "数量"), ({"Price": ""}, "价格是空的"),
    ({"Price": "abc"}, "价格不对"), ({"Price": "-5"}, "价格不对"),
    ({"Creator Username": " "}, "达人用户名是空的"), ({"Product ID": "1.72938E+18"}, "商品 ID不对"),
    ({"SKU ID": ""}, "SKU ID不对"), ({"Refunded Quantity": "2"}, "比数量还多"),
    ({"Commission Rate": "", "Actual Commission": ""}, "佣金是空的"),
    ({"Commission Rate": "0.15"}, "0.15%"), ({"Commission Rate": "150%"}, "佣金比例不对"),
    ({"Currency": "XYZ"}, "不支持的币种"), ({"Currency": ""}, "没有币种"),
    ({"Time Created": ""}, "下单时间是空的"), ({"Time Created": "soon"}, "日期看不懂"),
    ({"Time Created": "03/04/2026 10:00:00"}, "分不清月和日"),
    ({"Time Created": "2099-01-01"}, "还没到的日期"),
    ({"Currency": "IDR", "Price": "25.000"}, "看不出是多少")])
def test_unreadable_files_are_refused_whole(client, change, message):
    rows = _orders("anna", 3)
    out = _send(client, [rows[0], {**rows[1], **change}, rows[2]], status=400)
    assert message in out["error"], out
    assert _page(client)["to"] is None


@pytest.mark.parametrize("gone, named", [
    (["Commission Rate", "Actual Commission"], "佣金比例"), (["Refunded Quantity"], "退款数量"),
    (["Order Settlement Status", "Order Status"], "结算状态"), (["Price"], "价格"),
    (["SKU ID", "Quantity"], "SKU ID、数量")])
def test_missing_columns_are_named(client, gone, named):
    columns = [c for c in COLUMNS if c not in gone]
    out = _upload(client, ("a.csv", _csv(_orders("anna", 1), columns)), status=400)
    assert f"缺少这些列：{named}" in out["error"]


def test_other_files_are_not_taken_for_orders(client):
    out = _upload(client, ("a.csv", b"Campaign Name,Clicks\nC1,3\n"), status=400)
    assert "联盟订单" in out["error"]
    _upload(client, ("a.csv", b""), status=400)
    _upload(client, ("a.csv", _csv([])), status=400)
    _upload(client, ("a.pdf", b"x"), status=400)


def test_ids_that_excel_rounded_are_refused(client):
    rounded = [_order("anna", order=f"57646141303{n:04d}000") for n in range(1000, 1004)]
    assert "Excel" in _send(client, rounded, status=400)["error"]
    assert "Excel" in _send(client, [_order("anna", order="5.76461E+17")], status=400)["error"]
    # A real ID ends in 000 now and then.
    real = [_order("anna") for _ in range(40)] + [_order("anna", order="576461413038123000")]
    assert _send(client, real)["orders"] == 41


def test_the_same_line_twice_counts_once_and_a_changed_one_is_refused(client):
    line = _order("anna")
    assert _send(client, [line, line])["orders"] == 1
    out = _send(client, [line, {**line, "Quantity": 2}], status=400)
    assert "第 3 行：和第 2 行" in out["error"]


def test_unpaid_orders_are_left_out(client):
    out = _send(client, _orders("anna", 3) + [_order("anna", status="Customer Unpaid")])
    assert (out["orders"], out["unpaid"]) == (3, 1)
    out = _send(client, [_order("anna", status="Customer Unpaid")], status=400)
    assert "还没有付款" in out["error"]


def test_of_two_names_for_one_column_the_first_counts(client):
    """The seller's file may carry the total rate and the creator's part of it."""
    rows = [{**r, "Creator name": "Anna Lee", "Standard Commission Rate": "3%"}
            for r in _orders("anna", 12)]
    _upload(client, ("a.csv", _csv(rows, COLUMNS + ["Creator name", "Standard Commission Rate"])))
    assert _found(client)["anna"]["commission_pct"] == 15
    twice = _csv(rows).replace(b"Buyer Username", b"Price", 1)
    assert "有两列都是「Price」" in _upload(client, ("a.csv", twice), status=400)["error"]


# ---- what an order means -------------------------------------------------------------------
def _line(**change):
    return acq_imports.read_creator_orders(
        _csv([{**_order("anna"), **change}], [*COLUMNS, *(set(change) - set(COLUMNS))]), "a.csv")


def _only(**change):
    return next(iter(_line(**change)["rows"].values()))


def test_the_price_is_what_the_item_really_brought_in():
    assert _only()["price"] == 25
    assert _only(**{"Est. Commission Base": "40", "Quantity": 2})["price"] == 20
    # $5 of it went back to the buyer, who kept the goods.
    assert _only(**{"Est. Commission Base": "25", "Actual Commission Base": "20"})["price"] == 20
    waiting = _only(**{"Est. Commission Base": "25", "Actual Commission Base": "0",
                       "Order Settlement Status": "Pending"})
    assert waiting["price"] == 25


def test_commission_is_what_was_paid_or_else_the_rate():
    assert _only(**{"Actual Commission": "3.10"})["commission_amount"] == D("3.10")
    assert _only(**{"Actual Commission": "0", "Actual Shop Ads Commission Payment": "2",
                    "Actual Affiliate Partner Commission": "0.5"})["commission_amount"] == D("2.50")
    # TikTok writes 0 until the order has settled.
    for change in ({"Actual Commission": "0"},
                   {"Actual Commission": "0", "Order Settlement Status": "Pending"}):
        line = _only(**change)
        assert (line["commission_amount"], line["commission_pct"]) == (None, 15)


@pytest.mark.parametrize("change, back", [
    ({"Refunded Quantity": 1}, 1), ({"Returned Quantity": 1}, 1),
    ({"Fully Returned or Refunded": "Yes"}, 1), ({"Refunded Quantity": 0}, 0),
    # Cancelled before it was sent: the money went back, the goods never left.
    ({"Refunded Quantity": 1, "Order Status": "Cancelled"}, 0),
    ({"Refunded Quantity": 1, "Time Order Delivered": ""}, 0),
    ({"Refunded Quantity": 1, "Time Order Delivered": "2026-01-02"}, 1)])
def test_refunded_or_cancelled(change, back):
    line = _only(**{"Order Settlement Status": "Ineligible", **change})
    assert line["refunded_quantity"] == back
    pack = acq_imports.orders_pack()
    assert engine.standing(line["settlement_status"].lower(), back, pack["statuses"]) == (
        engine.SETTLED if back else engine.CANCELLED)


def test_a_file_that_only_says_delivered_still_tells_them_apart():
    columns = [c for c in COLUMNS if c != "Refunded Quantity"] + ["Time Order Delivered"]
    rows = [{**_order("anna", status="Ineligible"), "Time Order Delivered": d}
            for d in ("2026-01-02 10:00", "")]
    lines = acq_imports.read_creator_orders(_csv(rows, columns), "a.csv")["rows"].values()
    assert [r["refunded_quantity"] for r in lines] == [1, 0]


def test_only_settled_orders_decide(client):
    _send(client, _orders("anna", 12) + [
        _order("anna", status="Pending"), _order("anna", status="Frozen"),
        _order("anna", status="Under Review"), _order("anna", status=""),
        _order("anna", status="Ineligible", placed="Cancelled", refunded=1),
        _order("anna", status="Pending", placed="Cancelled")])
    page, anna = _page(client), _found(client)["anna"]
    assert (anna["orders"], anna["pending"], anna["profit"]) == (12, 4, 87)
    assert anna["pending_sales"] == 100
    assert page["unknown"] == ["Completed", "Under Review"]     # a blank falls to 订单状态


def test_several_items_and_several_orders(client):
    order = next(_ids)
    _send(client, _orders("anna", 9) + [
        _order("anna", order=order, quantity=3, refunded=1),
        _order("anna", order=order, sku="1729384756099999222", quantity=2)])
    anna = _found(client)["anna"]
    assert (anna["orders"], anna["units"], anna["refunded"]) == (10, 14, 1)
    assert anna["profit"] == round(13 * 7.25 - 14, 2)


# ---- files that overlap --------------------------------------------------------------------
def test_files_in_any_order_give_the_same_result(client):
    """Four files of one order, from placed to refunded: every upload order ends the same."""
    order = next(_ids)
    states = [{"status": "Pending"}, {"status": "Settled", "paid": ""},
              {"status": "Settled", "paid": "3.75"}, {"status": "Settled", "refunded": 1}]
    files = [_csv([_order("anna", order=order, **s)]) for s in states]
    for turn in itertools.permutations(files):
        client.delete("/api/acquisition/creators")
        for raw in turn:
            _upload(client, ("a.csv", raw))
        with db.session_scope() as session:
            row = session.query(AcqCreatorOrder).one()
            assert (row.settlement_status, row.refunded_quantity) == ("Settled", 1)
    client.delete("/api/acquisition/creators")
    _upload(client, *((f"{i}.csv", raw) for i, raw in enumerate(files)))      # all at once
    with db.session_scope() as session:
        assert session.query(AcqCreatorOrder).one().refunded_quantity == 1


def test_a_later_file_settles_what_was_waiting(client):
    lines = [_order("anna", status="Pending") for _ in range(12)]
    _send(client, lines)
    anna = _found(client)["anna"]
    assert (anna["verdict"], anna["profit"], anna["pending"]) == ("creator_few", None, 12)
    _send(client, [{**r, "Order Settlement Status": "Settled"} for r in lines[:11]])
    anna = _found(client)["anna"]
    assert (anna["orders"], anna["pending"], anna["verdict"]) == (11, 1, "creator_more")


def test_one_bad_file_stops_the_whole_upload(client):
    out = _upload(client, ("good.csv", _csv(_orders("anna", 2))),
                  ("bad.csv", _csv([_order("bella", price="x")])), status=400)
    assert out["error"].startswith("bad.csv：第 2 行") and _page(client)["to"] is None


# ---- costs ------------------------------------------------------------------------------------
def test_no_costs_show_sales_but_no_profit(client):
    _product(client, product_id="1729384756000000002", name="水杯", product_cost="")
    _send(client, _orders("anna", 12) + _orders("bella", 12, item="1729384756000000002")
          + _orders("anna", 1, item="1729384756000000003") + _orders("dora", 12, currency="GBP"))
    found = _found(client)
    for creator, reason, lacking in (("anna", "no_costs", ["1729384756000000003"]),
                                     ("bella", "no_costs", ["水杯"]),
                                     ("dora", "currency", ["瑜伽垫"])):
        c = found[creator]
        assert (c["reason"], c["lacking"], c["profit"], c["key"]) == (reason, lacking, None, None)
        assert c["sales"] and c["orders"] >= 12
    assert _overview(client)["actions"]["items"] == []


def test_a_product_with_several_skus_goes_by_its_own_or_the_strictest(client):
    _product(client, sku=SKU, product_cost="8")
    _product(client, sku="OTHER", product_cost="9")
    _send(client, _orders("anna", 12) + _orders("bella", 12, sku="1729384756099999222"))
    found = _found(client)
    assert (found["anna"]["cost"], found["anna"]["guessed"]) == (16, False)
    assert (found["bella"]["cost"], found["bella"]["guessed"]) == (14, False)    # the one without a SKU
    client.delete(f"/api/acquisition/products/{_overview(client)['products'][0]['id']}")


def test_strictest_sku(client):
    first = _overview(client)["products"][0]["id"]
    client.delete(f"/api/acquisition/products/{first}")
    _product(client, sku="S", product_cost="6")
    _product(client, sku="L", product_cost="9")
    _send(client, _orders("anna", 12))
    anna = _found(client)["anna"]
    assert (anna["cost"], anna["guessed"]) == (17, True)
    assert _page(client)["shares"] == {}                 # no telling whose sales these are


def test_old_costs_are_flagged(client):
    _send(client, _orders("anna", 12))
    from agent_team.models import AcqProduct
    with db.session_scope() as session:
        session.query(AcqProduct).update({"costs_at": datetime.utcnow() - timedelta(days=100)})
    anna = _found(client)["anna"]
    assert anna["costs_stale"] and anna["costs_age_days"] == 100


# ---- samples ------------------------------------------------------------------------------------
def test_samples_are_entered_and_forgotten(client):
    _send(client, _orders("anna", 12))
    _sample(client, " @Anna ", "3")
    assert _found(client)["anna"]["profit"] == 45
    _sample(client, "newface", 4)
    new = _found(client)["newface"]
    assert (new["verdict"], new["stake"], new["orders"]) == ("creator_pause", 56, 0)
    _sample(client, "anna", 0)
    _sample(client, "newface", 0)
    assert set(_found(client)) == {"anna"} and _found(client)["anna"]["profit"] == 87


def test_samples_without_a_file_that_would_show_orders_prove_nothing(client, monkeypatch):
    _sample(client, "newface", 4)
    assert _found(client)["newface"]["verdict"] == "creator_few"           # no file at all
    _send(client, _new())
    new = _found(client)["newface"]
    assert new["verdict"] == "creator_pause"
    _answer(client, new["key"])
    _on(monkeypatch, TODAY + timedelta(days=20))
    _sample(client, "newface", 8)
    assert _found(client)["newface"]["verdict"] == "creator_few"           # none since then
    _send(client, [_order("zoe", ago=-15, status="Pending")])
    assert _found(client)["newface"]["verdict"] == "creator_pause"
    client.delete("/api/acquisition/creators")
    assert _found(client)["newface"]["verdict"] == "creator_few"


@pytest.mark.parametrize("creator, samples, product", [
    ("", 1, None), ("a b", 1, None), ("anna", "x", None), ("anna", "", None), ("anna", -1, None),
    ("anna", 1.5, None), ("anna", 1001, None), ("anna", 1, "999"), ("x" * 129, 1, None)])
def test_bad_samples_are_refused(client, creator, samples, product):
    _sample(client, creator, samples, product, status=400)


def test_samples_of_a_deleted_product_give_no_profit(client):
    other = _product(client, product_id="1729384756000000002", name="水杯")
    _send(client, _orders("anna", 12))
    _sample(client, "anna", 2, other)
    client.delete(f"/api/acquisition/products/{other}")
    anna = _found(client)["anna"]
    assert (anna["profit"], anna["reason"], anna["lacking"]) == (
        None, "no_costs", ["1729384756000000002"])


# ---- answers --------------------------------------------------------------------------------------
def test_weekly_holds_creators_by_money(client):
    _send(client, _orders("anna", 60, 3) + _orders("bella", 90, 22, rate="20%") + _new())
    week = _overview(client)["actions"]
    assert [(t["type"], t["creator"], t["stake"]) for t in week["items"]] == [
        ("creator", "bella", 350), ("creator", "anna", 71.25)]
    assert week["has_data"] and not week["stale"]


def test_more_of_a_product_that_is_sold_out_waits(client):
    pk = _overview(client)["products"][0]["id"]
    _send(client, _orders("anna", 60) + _orders("bella", 90, 22, rate="20%") + _new())
    client.post(f"/api/acquisition/products/{pk}", json={**PRODUCT, "stock": "0"})
    assert [t["creator"] for t in _overview(client)["actions"]["items"]] == ["bella"]
    assert _found(client)["anna"]["hold"] == "缺货，先补货"


def test_old_orders_give_no_weekly_actions(client):
    _send(client, _orders("anna", 60, ago=RULES["stale_days"] + 1))
    week = _overview(client)["actions"]
    assert week["items"] == [] and week["stale"] and _page(client)["stale"]
    _send(client, _new())
    assert len(_overview(client)["actions"]["items"]) == 1


def test_done_judges_only_later_orders_and_samples(client, monkeypatch):
    _send(client, _orders("bella", 90, 30))
    _sample(client, "bella", 2)
    key = _found(client)["bella"]["key"]
    assert _found(client)["bella"]["verdict"] == "creator_refunds"
    _answer(client, key)
    bella = _found(client)["bella"]
    assert (bella["verdict"], bella["orders"], bella["samples"]) == ("creator_few", 0, 0)
    assert "处理之后" in bella["why"] and _overview(client)["actions"]["items"] == []
    _on(monkeypatch, TODAY + timedelta(days=40))
    _send(client, _orders("bella", 12, ago=-10))
    _sample(client, "bella", 3)
    bella = _found(client)["bella"]
    assert (bella["verdict"], bella["orders"], bella["samples"]) == ("creator_more", 12, 1)
    assert bella["key"] != key


def test_a_lower_rate_is_judged_once_it_is_in_force(client, monkeypatch):
    _send(client, _orders("carl", 40, rate="40%"))
    _answer(client, _found(client)["carl"]["key"])
    _on(monkeypatch, TODAY + timedelta(days=60))
    _send(client, _orders("carl", 12, rate="40%", ago=-29))         # still the old rate
    assert _found(client)["carl"]["verdict"] == "creator_few"
    _send(client, _orders("carl", 12, rate="20%", ago=-31))
    carl = _found(client)["carl"]
    assert (carl["orders"], carl["commission_pct"], carl["verdict"]) == (12, 20, "creator_more")


def test_declined_and_later(client, monkeypatch):
    _send(client, _orders("anna", 60) + _orders("carl", 40, rate="40%") + _new())
    _answer(client, _found(client)["anna"]["key"], "declined")
    _answer(client, _found(client)["carl"]["key"], "later")
    assert _overview(client)["actions"]["items"] == []
    assert _found(client)["anna"]["answer"]["label"] == "不做"
    _on(monkeypatch, TODAY + timedelta(days=7))
    assert [t["creator"] for t in _overview(client)["actions"]["items"]] == ["carl"]
    page = _page(client)
    assert {(h["creator"], h["label"]) for h in page["handled"]} == {("anna", "不做"), ("carl", "稍后")}
    for h in page["handled"]:
        assert client.delete(f"/api/acquisition/actions/{h['id']}").status_code == 200
    assert len(_overview(client)["actions"]["items"]) == 2


def test_only_verdicts_that_ask_for_something_can_be_answered(client):
    _send(client, _orders("anna", 5))
    _answer(client, _found(client)["anna"]["key"], status=409)


# ---- 效果追踪 ----------------------------------------------------------------------------------------
def _result(client):
    return _overview(client)["results"][0]


@pytest.mark.parametrize("before, after, days, state, shown", [
    (dict(rate="40%"), dict(rate="20%"), 31, "better", (40, 20)),
    (dict(rate="40%"), dict(rate="40%"), 31, "unclear", (40, 40)),
    (dict(refunded=16), dict(refunded=1), 1, "better", (40, 2.5)),
    (dict(refunded=16), dict(refunded=15), 1, "unclear", (40, 37.5))])
def test_what_followed_a_change(client, monkeypatch, before, after, days, state, shown):
    _send(client, _orders("carl", 40, **before))
    _answer(client, _found(client)["carl"]["key"])
    r = _result(client)
    assert r["state"] == "waiting" and "10 个" in r["note"] and r["title"] == "@carl"
    _on(monkeypatch, TODAY + timedelta(days=80))
    _send(client, _orders("carl", 40, ago=-days, **after))
    r = _result(client)
    assert (r["state"], (r["before"], r["after"]), r["note"]) == (state, shown, "")


def test_more_work_is_followed_by_orders_a_week(client, monkeypatch):
    _send(client, [r for ago in range(28) for r in _orders("anna", 2, ago=ago)])
    _answer(client, _found(client)["anna"]["key"])
    assert _result(client)["state"] == "waiting" and "28 天" in _result(client)["note"]
    _on(monkeypatch, TODAY + timedelta(days=28))
    _send(client, [r for day in range(1, 29) for r in _orders("anna", 4, ago=-day, status="Pending")])
    r = _result(client)
    assert (r["state"], r["aim"], r["before"], r["after"]) == ("better", "orders", 14, 28)


def test_a_change_is_followed_until_the_next_one(client, monkeypatch):
    _send(client, _orders("carl", 40, 16))
    _answer(client, _found(client)["carl"]["key"])
    _on(monkeypatch, TODAY + timedelta(days=20))
    _send(client, _orders("carl", 40, 16, ago=-5))
    _answer(client, _found(client)["carl"]["key"])
    _on(monkeypatch, TODAY + timedelta(days=60))
    _send(client, _orders("carl", 40, 1, ago=-30))
    got = [(r["state"], r["after"]) for r in _overview(client)["results"]]
    assert got == [("better", 2.5), ("unclear", 40)]


# ---- the creator share ----------------------------------------------------------------------------------
def test_the_creator_share_comes_from_the_orders(client):
    pk = _overview(client)["products"][0]["id"]
    _send(client, _orders("anna", 20, ago=3) + _orders("bella", 4, ago=5, rate="20%")
          + [_order("anna", ago=1, status="Pending")] + _orders("anna", 9, ago=40)
          + [_order("anna", ago=2, status="Ineligible", placed="Cancelled")])
    share = _page(client)["shares"][str(pk)]
    assert (share["sales"], share["commission_pct"]) == (625, 15.8)
    assert share["to"] == (TODAY - timedelta(days=1)).isoformat()
    url = f"/api/acquisition/products/{pk}/tiktok"
    r = client.post(url, json={"commission_pct": "15", "creator_share_pct": "9",
                               "total_sales": "1,900"})
    p = r.get_json()["product"]
    assert p["creator_share_pct"] == 32.9                  # 625 / 1900, rounded up
    # Typed in, it still gives the figures of step 1.
    p = client.post(url, json={"commission_pct": "15", "creator_share_pct": "60",
                               "total_sales": ""}).get_json()["product"]
    assert p["tiktok"]["target"] == 6.67
    for total, message in (("600", "还少"), ("x", "不是数字"), ("0", "不是数字")):
        r = client.post(url, json={"commission_pct": "15", "total_sales": total})
        assert r.status_code == 400 and message in r.get_json()["error"]
    other = _product(client, product_id="1729384756000000002")
    r = client.post(f"/api/acquisition/products/{other}/tiktok",
                    json={"commission_pct": "15", "total_sales": "100"})
    assert "还没有这个商品的达人订单" in r.get_json()["error"]


# ---- the rest -----------------------------------------------------------------------------------------------
def test_the_table_has_every_creator_and_no_formula(client, monkeypatch):
    monkeypatch.setattr(acq_actions, "MAX_CREATORS", 1)
    monkeypatch.setattr(acq_actions, "MAX_FEW", 1)
    _send(client, _orders("=cmd()", 12) + _orders("bella", 90, 22, rate="20%")
          + _orders("few1", 2) + _orders("few2", 1))
    page = _page(client)
    assert (len(page["creators"]), page["more"], len(page["few"]), page["few_count"]) == (1, 1, 1, 2)
    r = client.get("/api/acquisition/creators/export")
    sheet = load_workbook(io.BytesIO(r.data)).active
    cells = {row[1].value: row for row in sheet.iter_rows(min_row=2)}
    assert set(cells) == {"=cmd()", "bella", "few1", "few2"}
    assert cells["=cmd()"][1].data_type == "s"
    assert cells["bella"][14].value == 100


def test_companies_are_kept_apart(client):
    _send(client, _orders("anna", 60))
    _sample(client, "anna", 2)
    key, pk = _found(client)["anna"]["key"], _overview(client)["products"][0]["id"]
    other = _client("b@example.com")
    assert _page(other)["creators"] == [] and _page(other)["shares"] == {}
    _answer(other, key, status=409)
    r = other.post("/api/acquisition/creators/samples",
                   json={"creator": "anna", "product": pk, "samples": 9})
    assert r.status_code == 400
    _product(other)
    _send(other, _orders("anna", 12, rate="40%"))
    assert _found(client)["anna"]["orders"] == 60 and _found(client)["anna"]["samples"] == 2
    _answer(client, key)
    action = _page(client)["handled"][0]["id"]
    assert other.delete(f"/api/acquisition/actions/{action}").status_code == 404
    other.delete("/api/acquisition/creators")
    assert _page(client)["to"] and _page(other)["to"] is None


def test_clearing_keeps_samples_and_answers(client):
    _send(client, _orders("anna", 60))
    _sample(client, "anna", 2)
    _answer(client, _found(client)["anna"]["key"])
    assert client.delete("/api/acquisition/creators").get_json()["deleted"] == 60
    with db.session_scope() as session:
        assert session.query(AcqCreatorOrder).count() == 0
        assert session.query(AcqCreator).one().samples == 2
        assert session.query(AcqAction).one().platform == "tiktok"
    assert len(_page(client)["handled"]) == 1


def test_sign_in_and_uploads_are_checked(client):
    out = app.app.test_client()
    for method, path in (("get", ""), ("post", ""), ("delete", ""), ("get", "/export"),
                         ("post", "/samples")):
        assert getattr(out, method)(f"/api/acquisition/creators{path}").status_code == 401
    assert client.post("/api/acquisition/creators").status_code == 400
    assert client.post("/api/acquisition/creators/samples", data="x").status_code == 400


@pytest.mark.parametrize("change", [
    lambda p: p["columns"].pop("creator"), lambda p: p["columns"].update(extra=["X"]),
    lambda p: p["rules"].pop("min_orders"), lambda p: p["statuses"].pop("settled"),
    lambda p: p.update(yes_words=[True]), lambda p: p["statuses"]["pending"].append("Settled"),
    lambda p: p["columns"]["price"].append("Quantity")])
def test_broken_rules_stop_the_start(monkeypatch, change):
    load = acq_costs.load_yaml

    def broken(name):
        pack = load(name)
        if name == "tiktok_orders":
            change(pack)
        return pack

    monkeypatch.setattr(acq_costs, "load_yaml", broken)
    with pytest.raises(acq_costs.PackError):
        acq_actions.validate_packs()


def test_money_reads_as_the_page_writes_it():
    sheet = acq_costs.sheet_pack()
    assert [acq_costs.money_text(D(v), c, sheet) for v, c in (
        ("1234.5", "USD"), ("-3", "GBP"), ("1234.5", "JPY"), ("9.999", "THB"))] == [
        "US$1,234.50", "-£3.00", "JP¥1,235", "THB 10.00"]


def test_starts_use_the_latest_answer():
    answers = [{"place": ["a", "USD"], "decided_on": d, "state": "done", "kind": k,
                "baseline": {"samples": n}} for d, k, n in (
        ("2026-05-01", engine.REFUNDS, 1), ("2026-06-01", engine.CUT, 4),
        ("2026-04-01", engine.MORE, 0))]
    start = acq_creators._starts(answers, RULES)["a", "USD"]
    assert (str(start["day"]), str(start["from"]), start["samples"]) == (
        "2026-06-01", "2026-07-01", 4)
