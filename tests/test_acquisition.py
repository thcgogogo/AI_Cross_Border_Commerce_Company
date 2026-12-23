"""
test_acquisition.py — AI 获客 step 1: 产品成本表, the 获客上限 and 佣金 + 广告上限.

  - The worked examples of the design doc give the same numbers here.
  - A missing cost gives no limit and names what is missing; nothing unreadable is read
    as 0; rounded ceilings never exceed the exact figure.
  - Files: all or nothing, blank cells keep saved values, Excel-damaged IDs are refused.
  - Every row belongs to one company.

Network-free. Run from the project root:

    .venv/bin/python -m pytest tests/test_acquisition.py -v
"""
import io
import os
import sys
from datetime import datetime, timedelta
from decimal import Decimal as D

import pytest
from openpyxl import Workbook, load_workbook

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import acq_costs, db  # noqa: E402
from agent_team.customers import CustomerStore  # noqa: E402
from agent_team.models import AcqProduct  # noqa: E402

# The design doc's example: $25 price, $14 of other costs, $5 to keep.
EXAMPLE = {"price": D(25), "product_cost": D(6), "shipping_cost": D("4.25"),
           "fee_pct": D(15), "keep_profit": D(5), "refund_pct": None}
FORM = {"platform": "tiktok", "product_id": "1729384756473827194", "sku": "RED-M",
        "name": "瑜伽垫", "currency": "USD", "price": "25", "product_cost": "6",
        "shipping_cost": "4.25", "fee_pct": "15", "keep_profit": "5"}
AMAZON = {**FORM, "platform": "amazon", "product_id": "B0ABCD1234"}
HEAD = ["平台", "商品 ID", "SKU", "币种", "售价", "商品成本", "运费", "平台费率（%）", "每单想留的利润"]
ROW = ["TikTok Shop", "1729384756473827194", "", "USD", 25, 6, 4.25, 15, 5]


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


def _add(client, **changes):
    r = client.post("/api/acquisition/products", json={**FORM, **changes})
    assert r.status_code == 200, r.get_json()
    return r.get_json()["product"]


def _products(client):
    return client.get("/api/acquisition").get_json()["products"]


def _xlsx(*rows, header=HEAD, percent=False):
    book = Workbook()
    for row in (header, *rows):
        book.active.append(row)
    if percent:
        for cell in book.active["H"][1:]:
            cell.number_format = "0%"
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def _import(client, raw, name="costs.xlsx"):
    return client.post("/api/acquisition/products/import",
                       data={"file": (io.BytesIO(raw), name)})


# ---- the limit ------------------------------------------------------------------
def test_worked_example_limit():
    assert acq_costs.limit(EXAMPLE) == {
        "state": "ok", "other_costs": 14.0, "kept": 11.0, "break_even_pct": 44.0,
        "spend": 6.0, "limit_pct": 24.0}


def test_refunded_orders_lose_their_costs():
    out = acq_costs.limit({**EXAMPLE, "refund_pct": D(5)})
    assert (out["spend"], out["limit_pct"]) == (4.75, 19.0)


@pytest.mark.parametrize("commission, targets", [
    (10, (4.8, 5.6, 7.1)), (15, (5.1, 6.7, 11.1)), (20, (5.6, 8.3, 25.0))])
def test_worked_example_ad_targets(commission, targets):
    for share, expected in zip((30, 60, 100), targets):
        exact = 1 / acq_costs.ad_share(EXAMPLE, D(commission), D(share))
        assert round(float(exact), 1) == expected
        shown = acq_costs.tiktok({**EXAMPLE, "commission_pct": D(commission),
                                  "creator_share_pct": D(share)})
        assert exact <= D(str(shown["target"])) < exact + D("0.01")


def test_worked_example_cost_of_ignoring_commission():
    def kept(share):
        return acq_costs.tiktok({**EXAMPLE, "commission_pct": D(15),
                                 "creator_share_pct": D(share)})["kept_if_ignored"]
    assert (kept(60), kept(100)) == (2.75, 1.25)
    out = acq_costs.tiktok({**EXAMPLE, "commission_pct": D(15), "creator_share_pct": D(60)})
    assert out["max_commission_pct"] == 24.0 and round(out["combined_target"], 1) == 4.2


def test_commission_alone_can_use_up_the_limit():
    out = acq_costs.tiktok({**EXAMPLE, "commission_pct": D(24), "creator_share_pct": D(100)})
    assert out["state"] == "no_ads" and "target" not in out and not out["commission_over"]
    # Over the ceiling, but few creator orders: ads still have room, and the page says so.
    out = acq_costs.tiktok({**EXAMPLE, "commission_pct": D(30), "creator_share_pct": D(30)})
    assert out["state"] == "ok" and out["commission_over"]


def test_states_without_a_limit():
    missing = acq_costs.limit({**EXAMPLE, "product_cost": None, "fee_pct": None})
    assert missing == {"state": "missing", "missing": ["商品成本", "平台费率"]}
    loss = acq_costs.limit({**EXAMPLE, "product_cost": D(20)})
    assert loss["state"] == "loss" and loss["kept"] == -3.0 and "spend" not in loss
    tight = acq_costs.limit({**EXAMPLE, "keep_profit": D(11)})
    assert tight["state"] == "no_room" and tight["break_even_pct"] == 44.0
    for product in ({"price": None}, {"product_cost": D(20)}, {"keep_profit": D(11)}):
        assert set(acq_costs.tiktok({**EXAMPLE, **product})) == {"state"}


def test_rounding_never_loosens_a_limit():
    product = {**EXAMPLE, "price": D("19.99"), "fee_pct": D("8.75"), "refund_pct": D("3.3")}
    exact = D("19.99") * (1 - D("0.033")) - D("10.25") - D("19.99") * D("0.0875") - 5
    out = acq_costs.limit(product)
    assert 0 <= exact - D(str(out["spend"])) < D("0.01")
    assert 0 <= exact / D("19.99") * 100 - D(str(out["limit_pct"])) < D("0.1")


# ---- reading input --------------------------------------------------------------
@pytest.mark.parametrize("field, value, message", [
    ("price", "abc", "售价不是数字"), ("price", "0", "售价要大于 0"),
    ("price", "0.001", "售价要大于 0"), ("price", "nan", "售价不是数字"),
    ("price", "1e5", "售价不是数字"), ("price", True, "售价不是数字"),
    ("product_cost", "-1", "不能是负数"), ("product_cost", "6,50", "不是数字"),
    ("product_cost", "1.234,56", "不是数字"), ("product_cost", "9999999999", "太大了"),
    ("fee_pct", "101", "不能超过 100%"), ("fee_pct", "0.15", "请填 15"),
    ("stock", "1.5", "库存要填整数"), ("currency", "", "请填写币种"),
    ("currency", "ABC", "不支持的币种"), ("platform", "eBay", "平台只能是"),
    ("product_id", "", "请填写商品 ID"), ("product_id", "B0ABCD1234", "格式不对"),
    ("product_id", "1.72938E+18", "被 Excel 改成了近似值"), ("name", "长" * 256, "太长"),
])
def test_bad_input_is_named_and_not_saved(fresh, field, value, message):
    client = _client()
    r = client.post("/api/acquisition/products", json={**FORM, field: value})
    assert r.status_code == 400 and message in r.get_json()["error"]
    assert _products(client) == []


def test_every_problem_is_listed_at_once(fresh):
    r = _client().post("/api/acquisition/products",
                       json={**FORM, "price": "x", "fee_pct": "200", "currency": ""})
    assert len(r.get_json()["errors"]) == 3
    assert _client("b@example.com").post("/api/acquisition/products",
                                         json=["not a product"]).status_code == 400


def test_amounts_may_be_written_the_usual_ways(fresh):
    p = _add(_client(), price="$1,234.50", fee_pct="15%", stock="1,200",
             product_id=" 1729384756473827194 ")
    assert (p["price"], p["fee_pct"], p["product_id"], p["stock"]) == (
        1234.5, 15.0, FORM["product_id"], 1200)


# ---- the sheet ------------------------------------------------------------------
def test_product_is_added_changed_and_deleted(fresh):
    client = _client()
    p = _add(client)
    assert p["limit"]["limit_pct"] == 24.0 and p["tiktok"]["combined_target"] == 4.17
    r = client.post(f"/api/acquisition/products/{p['id']}", json={**FORM, "refund_pct": "5"})
    assert r.get_json()["product"]["limit"]["limit_pct"] == 19.0
    r = client.post(f"/api/acquisition/products/{p['id']}", json={**FORM, "product_cost": ""})
    assert r.get_json()["product"]["limit"]["missing"] == ["商品成本"]   # the form clears
    assert client.delete(f"/api/acquisition/products/{p['id']}").status_code == 200
    assert _products(client) == []


def test_the_same_product_is_kept_once(fresh):
    client = _client()
    _add(client)
    second = _add(client, sku="BLUE-M")                 # another SKU is another product
    r = client.post("/api/acquisition/products", json=FORM)
    assert r.status_code == 409 and "已经在成本表里" in r.get_json()["error"]
    r = client.post(f"/api/acquisition/products/{second['id']}", json=FORM)
    assert r.status_code == 409
    assert sorted(p["sku"] for p in _products(client)) == ["BLUE-M", "RED-M"]


def test_commission_is_kept_with_the_product(fresh):
    client = _client()
    p = _add(client)
    url = f"/api/acquisition/products/{p['id']}/tiktok"
    r = client.post(url, json={"commission_pct": "15", "creator_share_pct": "60"})
    assert r.get_json()["product"]["tiktok"]["target"] == 6.67
    assert r.get_json()["product"]["costs_at"] == p["costs_at"]
    client.post(f"/api/acquisition/products/{p['id']}", json=FORM)
    assert _products(client)[0]["tiktok"]["target"] == 6.67     # editing costs keeps it
    r = client.post(url, json={"commission_pct": "15"})
    assert r.status_code == 400 and r.get_json()["error"] == "请填写达人订单占比"
    amazon = _add(client, **AMAZON)
    assert "tiktok" not in amazon
    assert client.post(f"/api/acquisition/products/{amazon['id']}/tiktok",
                       json={"commission_pct": 1, "creator_share_pct": 1}).status_code == 404


def test_old_costs_are_flagged(fresh):
    client = _client()
    p = _add(client)
    assert p["costs_stale"] is False
    with db.session_scope() as s:
        s.get(AcqProduct, p["id"]).costs_at = datetime.utcnow() - timedelta(days=91)
    p = _products(client)[0]
    assert p["costs_stale"] is True and p["costs_age_days"] == 91


def test_a_company_reaches_only_its_own_products(fresh):
    mine, other = _client(), _client("b@example.com")
    p = _add(mine)
    url = f"/api/acquisition/products/{p['id']}"
    assert _products(other) == []
    assert other.post(url, json=FORM).status_code == 404
    assert other.delete(url).status_code == 404
    assert other.post(url + "/tiktok", json={"commission_pct": 1,
                                             "creator_share_pct": 1}).status_code == 404
    _add(other)                                          # the same ID in another company
    assert _import(other, _xlsx(ROW)).get_json()["added"] == 1
    assert [x["id"] for x in _products(mine)] == [p["id"]]


def test_sign_in_is_required(fresh):
    client = app.app.test_client()
    for url in ("/api/acquisition", "/api/acquisition/template"):
        assert client.get(url).status_code == 401
    for url in ("", "/1", "/1/tiktok", "/import"):
        assert client.post("/api/acquisition/products" + url, json={}).status_code == 401
    assert client.delete("/api/acquisition/products/1").status_code == 401


# ---- files ----------------------------------------------------------------------
def test_file_adds_and_updates(fresh):
    client = _client()
    second = ["亚马逊", "b0abcd1234", "", "usd", 40, 10, 5, 15, 8]
    r = _import(client, _xlsx(ROW, second, [None] * 9, header=HEAD))
    assert r.get_json() == {"ok": True, "added": 2, "updated": 0, "ignored_columns": []}
    assert {p["product_id"] for p in _products(client)} == {ROW[1], "B0ABCD1234"}
    # A later file with fewer columns, and a blank, changes only what it holds.
    r = _import(client, _xlsx(["tiktok", ROW[1], 30, None, "x"],
                              header=["平台", "商品ID", "售价", "商品成本", "备注"]))
    assert r.get_json()["updated"] == 1 and r.get_json()["ignored_columns"] == ["备注"]
    p = next(p for p in _products(client) if p["platform"] == "tiktok")
    assert (p["price"], p["product_cost"], p["currency"]) == (30.0, 6.0, "USD")


def test_a_stock_file_does_not_refresh_old_costs(fresh):
    client = _client()
    p = _add(client, sku="")
    with db.session_scope() as s:
        s.get(AcqProduct, p["id"]).costs_at = datetime.utcnow() - timedelta(days=91)
    head = ["平台", "商品ID", "库存"]
    assert _import(client, _xlsx(["tiktok", "'" + p["product_id"], 40], header=head)).status_code == 200
    now = _products(client)
    assert len(now) == 1 and now[0]["stock"] == 40 and now[0]["costs_stale"] is True
    _import(client, _xlsx(ROW))
    assert _products(client)[0]["costs_stale"] is False


def test_file_is_all_or_nothing(fresh):
    client = _client()
    bad = ["TikTok Shop", "1729384756473827195", "", "USD", "x", 6, 4.25, 15, 5]
    r = _import(client, _xlsx(ROW, bad, ROW))
    assert r.status_code == 400 and _products(client) == []
    assert r.get_json()["errors"] == ["第 3 行：售价不是数字：x", "第 4 行：和第 2 行是同一个商品。"]


def test_excel_damaged_ids_are_refused(fresh):
    client = _client()
    damaged = list(ROW)
    damaged[1] = 1.72938475647383e18                     # what Excel keeps of a 19-digit ID
    r = _import(client, _xlsx(damaged))
    assert r.status_code == 400 and "被 Excel 改成了近似值" in r.get_json()["error"]
    head = ",".join(HEAD)
    line = "tiktok,1.72938E+18,,USD,25,6,4.25,15,5"
    r = _import(client, f"{head}\n{line}\n".encode(), "costs.csv")
    assert r.status_code == 400 and "被 Excel 改成了近似值" in r.get_json()["error"]


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "gbk"])
def test_csv_encodings(fresh, encoding):
    client = _client()
    text = ",".join(HEAD) + "\r\n" + ",".join(str(c) for c in ROW) + "\r\n"
    assert _import(client, text.encode(encoding), "costs.csv").get_json()["added"] == 1
    assert _products(client)[0]["limit"]["limit_pct"] == 24.0


def test_percent_formatted_cells_read_as_shown(fresh):
    client = _client()
    row = list(ROW)
    row[7] = 0.15
    assert _import(client, _xlsx(row, percent=True)).status_code == 200
    assert _products(client)[0]["fee_pct"] == 15.0


def test_unusable_files_say_why(fresh):
    client = _client()
    for raw, name, message in (
            (b"PK\x03\x04 broken", "costs.xlsx", "打不开"),
            (b"x", "costs.pdf", ".xlsx 或 .csv"),
            (b"", "costs.csv", "第一行要写列名"),
            ("售价\n25\n".encode(), "costs.csv", "缺少「平台」列"),
            ("平台,ASIN,商品ID\n".encode(), "costs.csv", "有两列都是"),
            ("平台,ASIN\n".encode(), "costs.csv", "文件里没有商品"),
            (b"MZ" + b"\0" * 20, "costs.xlsx", "可执行程序")):
        r = _import(client, raw, name)
        assert r.status_code == 400 and message in r.get_json()["error"], (name, r.get_json())
    assert client.post("/api/acquisition/products/import").status_code == 400


def test_long_error_lists_are_cut(fresh):
    r = _import(_client(), _xlsx(*[["eBay", str(n)] for n in range(30)]))
    errors = r.get_json()["errors"]
    assert len(errors) == acq_costs.MAX_ERRORS + 1 and "还有 10 处" in errors[-1]


def test_template_can_be_filled_in_and_imported(fresh):
    client = _client()
    r = client.get("/api/acquisition/template")
    book = load_workbook(io.BytesIO(r.data))
    page = book.active
    header = [c.value for c in page[1]]
    assert page["B2"].number_format == "@"               # a long ID stays whole
    values = dict(zip(HEAD, ROW))
    names = {"运费和履约": "运费", "售价（折后）": "售价"}
    for at, name in enumerate(header, start=1):
        page.cell(row=2, column=at).value = values.get(names.get(name, name))
    out = io.BytesIO()
    book.save(out)
    assert _import(client, out.getvalue()).get_json()["added"] == 1
    assert _products(client)[0]["limit"]["limit_pct"] == 24.0


# ---- settings files and the page --------------------------------------------------
def test_broken_pack_stops_the_start(monkeypatch, tmp_path):
    acq_costs.validate_all_packs()
    monkeypatch.setattr(acq_costs, "PACKS_DIR", str(tmp_path))
    with pytest.raises(acq_costs.PackError):
        acq_costs.validate_all_packs()


def test_the_page_is_its_own_section(fresh):
    client = _client()
    for path in ("/acquisition", "/acquisition/amazon", "/acquisition/tiktok"):
        assert client.get(path).status_code == 200
        assert app.app.test_client().get(path).status_code == 302
    with open(os.path.join(ROOT, "frontend/js/main.js"), encoding="utf-8") as fh:
        source = fh.read()
    assert source.count('{ path: "/acquisition", label: "获客" }') == 2      # top bar and sheet
    agents = source.split("const AGENTS_PATHS = [", 1)[1].split("]", 1)[0]
    assert "acquisition" not in agents                                      # not part of 工作流
