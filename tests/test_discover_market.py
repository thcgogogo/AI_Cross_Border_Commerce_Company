"""
test_discover_market.py — 发现新品 step 5: Amazon 市场检查.

  - 太挤 only when the exact test shows that fewer than 1 launch in 10 succeeds; too few launches
    say so. An idea can go on without this check.
  - The approved example: 12,000 orders in 90 days, 96 for a typical new product, about 100 for
    the first batch.
  - Files are read whole or not at all; another niche, currency or an older file is refused, and
    two niches are never mixed.

The files are made up, in the layout of a real export (three lines, an empty one, the header;
shares as fractions). Network-free. Run from the project root:

    .venv/bin/python -m pytest tests/test_discover_market.py -v
"""
import csv
import io
import os
import sys
from datetime import date, timedelta
from decimal import Decimal as D

import openpyxl
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import acq_costs, db, disc_candidates, disc_market  # noqa: E402
from agent_team import disc_market_engine as engine  # noqa: E402
from agent_team.models import DiscCandidate, DiscMarketRow, Run  # noqa: E402
from tests.test_discover_trends import TODAY, _client, fresh  # noqa: E402,F401

URL = "/api/acquisition/discover"
RULES = disc_market.pack()["rules"]
IDEA = {"name": "Portable blender", "branded": "yes", "words": "portable blender",
        "price": "25", "product_cost": "5", "freight_cost": "1.25", "delivery_cost": "4",
        "fee_pct": "15", "keep_profit": "5", "click_cost": "0.80", "first_batch": "300",
        "one_off_cost": "800", "lead_weeks": "12"}
AS_OF = date(2026, 12, 20)
PRODUCTS = ["Product Name", "ASIN", "Brand", "Category", "Launch date",
            "Niche Click Count (Past 360 days)", "Click Share (past 360 days)",
            "Average Selling Price (past 360 days) (USD)", "Total Ratings",
            "Average Customer Rating", "Average BSR", "Buyable Offer Average 1P+3P (past 360 days)"]
TERMS = ["Search term", "Search Volume (Past 360 days)", "Search Volume Growth (Past 90 days)",
         "Search Volume Growth (Past 180 days)", "Click Share (Past 360 days)",
         "Search Conversion Rate (Past 360 days)", "Top Clicked Product 1 (Title)",
         "Top Clicked Product 1 (Asin)"]


def _file(tab, header, rows, niche="portable blender", updated="20.12.2026"):
    out = io.StringIO()
    out.write(f"\ufeffNiche Name: {niche}\nNiche Details - {tab}\nLast updated on {updated}\n\n")
    out.write(",".join(header) + "\n")
    csv.writer(out, quoting=csv.QUOTE_ALL, lineterminator="\n").writerows(rows)
    return out.getvalue().encode()


def _line(n, share, days, price="22.5", clicks=None):
    launched = (AS_OF - timedelta(days=days)).isoformat() if days is not None else ""
    return [f'Blender "{n}", 12 oz', f"B{n:09d}", "Acme", "Kitchen/Blenders", launched,
            str(clicks if clicks is not None else int(D(share) * 1_000_000)), share, price,
            "1000", "4.51", "120", "2"]


OLD = [_line(n, s, 900) for n, s in enumerate(["0.2", "0.15", "0.1", "0.08", "0.06"], start=1)]
NEW = [_line(n, s, 100, "18") for n, s in enumerate(["0.012", "0.008", "0.005"], start=11)]
WORDS = [["portable blender", "1000000", "0.1", "-0.078", "0.6", "0.04", "x", "B000000001"],
         ["blender bottle", "200000", "", "", "0.2", "0.04", "x", "B000000001"]]


def _products(rows=None, header=PRODUCTS, **about):
    return _file("Products Tab", header, OLD + NEW if rows is None else rows, **about)


def _terms(rows=None, header=TERMS, **about):
    return _file("Search Terms Tab", header, WORDS if rows is None else rows, **about)


def _ok(r, status=200):
    assert r.status_code == status, r.get_json()
    return r.get_json()


def _add(client, **changes):
    return _ok(client.post(URL, json={**IDEA, **changes}))["candidate"]


def _upload(client, idea, *files, status=200):
    out = _ok(client.post(f"{URL}/{idea['id']}/market", data={
        "files": [(io.BytesIO(raw), f"file{i}.csv") for i, raw in enumerate(files)]},
        content_type="multipart/form-data"), status)
    return out["candidate"] if status == 200 else out["error"]


def _numbers(client, idea, launched, succeeded, status=200):
    out = _ok(client.post(f"{URL}/{idea['id']}/launches",
                          json={"launched": launched, "succeeded": succeeded}), status)
    return out["candidate"] if status == 200 else out["error"]


def _listed(client):
    return client.get(URL).get_json()["candidates"][0]


# ---- new sellers' chances ----------------------------------------------------------------
@pytest.mark.parametrize("launched, succeeded, answer, says", [
    (50, 1, "no", "50 个新品里有 1 个成功，明显低于 10%"),
    (12, 3, "unknown", "可能只是碰巧"),
    (60, 12, "go", "60 个新品里有 12 个成功，明显高于 10%"),
    (28, 0, "unknown", "没有一个成功"), (29, 0, "no", "没有一个成功，明显低于"),
    (1, 1, "unknown", "可能只是碰巧"), (2, 2, "go", "明显高于"), (5000, 500, "unknown", "可能只是碰巧"),
    (0, 0, "unknown", "最近没有新品上架"), (None, None, "unknown", "还没填")])
def test_new_sellers_chances(launched, succeeded, answer, says):
    found, reason = engine.chances(launched, succeeded, RULES)
    assert found == answer and says in reason


def test_the_line_is_the_exact_five_percent():
    from math import comb
    low = lambda n, k: sum(comb(n, i) * 0.1 ** i * 0.9 ** (n - i) for i in range(k + 1))
    for n in range(1, 130):
        for k in range(n + 1):
            expected = "no" if low(n, k) <= 0.05 else "go" if 1 - low(n, k - 1) <= 0.05 else "unknown"
            assert engine.chances(n, k, RULES)[0] == expected, (n, k)


# ---- the approved example ----------------------------------------------------------------
def test_worked_example(fresh):  # noqa: F811
    client = _client()
    idea = _add(client)
    assert (idea["market"]["title"], idea["market"]["started"]) == ("还没查", False)
    m = _upload(client, idea, _products(), _terms())["market"]
    assert m["orders"] == {"count": 12000, "days": 90, "searches": 1200000, "conversion_pct": 4.0,
                           "terms": 2, "left_out": 0}
    assert m["batch"] == {"share_pct": 0.8, "sells": 96, "days": 90, "new": 3, "suggested": 100,
                          "lasts_days": 281}
    assert m["crowd"] == {"count": 8, "listed_pct": 61.5, "top": 5, "top_pct": 59.0, "new": 3,
                          "new_pct": 2.5, "undated": 0}
    assert m["niche"] == "portable blender" and m["lacks"] == [] and m["price"] == 22.5
    assert [(f["name"], f["as_of"], f["lines"]) for f in m["files"]] == [
        ("Products", "2026-12-20", 8), ("Search Terms", "2026-12-20", 2)]
    assert m["title"] == "看不出来" and "还没填新品数" in m["reason"]
    assert "首批 300 件大约要卖 9 个月，建议先进 100 件左右" in m["reason"]
    m = _numbers(client, idea, "60", "12")["market"]
    assert (m["title"], m["launched"], m["succeeded"], m["on"]) == (
        "新品有机会", 60, 12, TODAY.isoformat())
    assert _listed(client)["market"] == m
    with db.session_scope() as session:
        assert session.query(Run).count() == 0


# ---- what it does to the answer of the idea ------------------------------------------------
def _check(answer, name, started=True):
    return {"answer": answer, "title": f"T-{name}", "reason": name, "started": started}


@pytest.mark.parametrize("demand, allowed, market, label", [
    ("go", "go", "no", "T-M"), ("go", "papers", "no", "T-M"), ("unknown", "unknown", "no", "T-M"),
    ("no", "go", "no", "T-D"), ("go", "no", "no", "T-R"), ("go", "go", "go", "可以试卖"),
    ("go", "go", "unknown", "可以试卖"), ("go", "papers", "go", "先办证"),
    ("go", "unknown", "go", "可以继续查"), ("unknown", "go", "go", "还不知道")])
def test_it_comes_last(demand, allowed, market, label):
    out = disc_candidates.verdict(_check("go", "P"), _check(demand, "D"), _check(allowed, "R"),
                                  _check(market, "M"))
    assert out["label"] == label
    assert out["reasons"] == (["P", "D", "R", "M"] if out["answer"] != "no" else [label[-1]])


def test_an_idea_goes_on_without_it(fresh):  # noqa: F811
    client = _client()
    idea = _add(client)
    assert not any("新卖家" in r for r in idea["verdict"]["reasons"])
    assert disc_candidates.verdict(_check("go", "P"), _check("go", "D"), _check("go", "R"),
                                   idea["market"])["label"] == "可以试卖"
    crowded = _numbers(client, idea, 50, 1)
    assert crowded["verdict"]["label"] == "太挤" and len(crowded["verdict"]["reasons"]) == 1
    assert crowded["costs_at"] == idea["costs_at"]
    back = _numbers(client, idea, "", "")
    assert back["market"] == idea["market"] and back["verdict"] == idea["verdict"]


def test_the_market_price_replaces_the_typed_ones(fresh):  # noqa: F811
    client = _client()
    idea = _add(client, similar_prices=["30", "30", "30", "30", "30"])
    assert [p["basis"] for p in idea["check"]["prices"]] == ["own", "similar"]
    got = _upload(client, idea, _products([_line(1, "0.5", 900, "19"), _line(2, "0.1", 900, "40")]))
    assert [(p["label"], p["price"]) for p in got["check"]["prices"]] == [
        ("你的售价", 25.0), ("市场中间价", 19.0)]
    assert got["verdict"]["label"] == "赚不到" and "按市场中间价 US$19.00 算" in got["check"]["reason"]
    dear = _upload(client, idea, _products([_line(1, "0.5", 900, "40")]))
    assert dear["check"]["used"] == "own"                            # never above the seller's own
    assert dear["similar_prices"] == [30.0] * 5                      # still there for later


def test_a_price_counts_as_often_as_it_is_clicked():
    row = lambda price, clicks: {"price": D(price) if price else None, "clicks": clicks}
    assert engine.middle_price([row(10, 1), row(20, 100), row(30, 1)]) == 20
    assert engine.middle_price([row(10, 60), row(20, 20), row(30, 20)]) == 10
    assert engine.middle_price([row(10, 1), row(20, 1)]) == 10       # the careful one on a tie
    assert engine.middle_price([row(None, 100), row(30, 1), row(5, None), row(6, 0)]) == 30
    assert engine.middle_price([]) is None


# ---- what the files cannot say -------------------------------------------------------------
def test_too_few_new_products_give_no_batch(fresh):  # noqa: F811
    client = _client()
    idea = _add(client)
    m = _upload(client, idea, _products(OLD + NEW[:2]), _terms())["market"]
    assert m["batch"] is None and m["crowd"]["new"] == 2 and "首批" not in m["reason"]
    m = _upload(client, idea, _products(OLD + [_line(20, "0.01", None)]))["market"]
    assert (m["crowd"]["new"], m["crowd"]["undated"]) == (0, 1)


def test_a_new_product_is_one_of_the_last_year(fresh):  # noqa: F811
    client = _client()
    rows = [_line(1, "0.1", 364), _line(2, "0.1", 365), _line(3, "0.1", 0)]
    assert _upload(client, _add(client), _products(rows))["market"]["crowd"]["new"] == 2


@pytest.mark.parametrize("searches, sells, suggested", [
    ("1200000", 96, 100), ("55000", 4, None), ("125000", 10, 10), ("1800000", 144, 140),
    ("18000000", 1440, 1400)])
def test_the_batch_is_a_round_number(fresh, searches, sells, suggested):  # noqa: F811
    client = _client()
    words = [["blender", searches, "", "", "", "0.04", "", ""]]
    got = _upload(client, _add(client), _products(), _terms(words))["market"]["batch"]
    assert (got["sells"], got["suggested"]) == (sells, suggested)


def test_a_small_first_batch_needs_no_advice(fresh):  # noqa: F811
    client = _client()
    for units, said in (("190", False), ("200", True), ("", False)):
        m = _upload(client, _add(client, first_batch=units), _products(), _terms())["market"]
        assert ("建议先进 100 件" in m["reason"]) is said, units


def test_terms_without_figures_are_left_out(fresh):  # noqa: F811
    client = _client()
    words = WORDS + [["new word", "", "", "", "", "0.04", "", ""], ["rare", "5000", "", "", "", "", "", ""]]
    orders = _upload(client, _add(client), _terms(words))["market"]["orders"]
    assert (orders["count"], orders["terms"], orders["left_out"]) == (12000, 2, 2)


def test_one_file_is_enough_to_start(fresh):  # noqa: F811
    client = _client()
    idea = _add(client)
    m = _upload(client, idea, _terms())["market"]
    assert m["lacks"] == ["Products"] and m["price"] is None and m["orders"]["count"] == 12000
    m = _upload(client, idea, _products())["market"]
    assert m["lacks"] == [] and m["batch"]["sells"] == 96


def test_old_figures_are_marked(fresh):  # noqa: F811
    client = _client()
    for updated, stale in (("25.9.2026", False), ("24.9.2026", True)):
        m = _upload(client, _add(client), _terms(updated=updated))["market"]
        assert m["files"][0]["stale"] is stale


# ---- one niche per idea ----------------------------------------------------------------------
def test_another_niche_replaces_everything(fresh):  # noqa: F811
    client = _client()
    idea = _add(client)
    _numbers(client, idea, 50, 1)
    kept = _upload(client, idea, _products(), _terms())["market"]
    assert kept["launched"] == 50                                    # typed in before the files
    error = _upload(client, idea, _terms(niche="juicer"), status=400)
    assert "两份文件一起上传" in error and "juicer" in error
    assert _listed(client)["market"] == kept
    m = _upload(client, idea, _products(niche="juicer", updated="1.12.2026"),
                _terms(niche="juicer", updated="1.12.2026"))["market"]
    assert (m["niche"], m["launched"], m["title"]) == ("juicer", None, "看不出来")
    assert _numbers(client, idea, 12, 3)["market"]["niche"] == "juicer"
    assert "不是同一个细分市场" in _upload(client, idea, _products(), _terms(niche="juicer"), status=400)


def test_an_older_file_replaces_nothing(fresh):  # noqa: F811
    client = _client()
    idea = _add(client)
    before = _upload(client, idea, _products(), _terms())["market"]
    error = _upload(client, idea, _products(OLD[:1], updated="13.12.2026"), status=400)
    assert "已经有更新的 Products 文件（2026-12-20）" in error
    assert _listed(client)["market"] == before
    again = _upload(client, idea, _products(OLD[:1], niche="Portable Blender"))["market"]
    assert again["crowd"]["count"] == 1 and again["orders"] == before["orders"]


def test_clearing_and_deleting_leave_nothing(fresh):  # noqa: F811
    client = _client()
    idea, other = _add(client), _add(client, name="Other")
    for one in (idea, other):
        _upload(client, one, _products(), _terms())
        _numbers(client, one, 60, 12)
    cleared = _ok(client.delete(f"{URL}/{idea['id']}/market"))["candidate"]
    assert cleared["market"] == idea["market"] and cleared["check"] == idea["check"]
    with db.session_scope() as session:
        assert {r.candidate_id for r in session.query(DiscMarketRow)} == {other["id"]}
        assert session.get(DiscCandidate, idea["id"]).market_json is None
    _ok(client.delete(f"{URL}/{other['id']}"))
    with db.session_scope() as session:
        assert session.query(DiscMarketRow).count() == 0


# ---- reading -----------------------------------------------------------------------------------
def _read(raw, name="x.csv"):
    return disc_market.read_file(raw, name, "USD", TODAY)


def test_a_line_as_it_is_stored():
    one = _read(_products([_line(7, "0.1234", 100, "1,234.56", "12,345")], niche="cups, 12 oz"))
    assert (one["kind"], one["niche"], one["as_of"]) == ("product", "cups, 12 oz", AS_OF)
    assert one["rows"] == [{
        "row_key": "B000000007", "product_id": "B000000007", "name": 'Blender "7", 12 oz',
        "brand": "Acme", "launched_on": AS_OF - timedelta(days=100), "price": D("1234.56"),
        "clicks": 12345, "click_share_pct": D("12.34")}]
    word = _read(_terms())["rows"][0]
    assert (word["name"], word["searches"], word["conversion_pct"]) == ("portable blender", 1000000, 4)
    assert len(word["row_key"]) == 64


def test_a_workbook_reads_the_same():
    book = openpyxl.Workbook()
    for line in csv.reader(io.StringIO(_products().decode("utf-8-sig"))):
        book.active.append(line)
    for row in book.active.iter_rows(min_row=6, min_col=7, max_col=7):
        row[0].value, row[0].number_format = float(row[0].value), "0.00%"
    out = io.BytesIO()
    book.save(out)
    assert _read(out.getvalue(), "x.xlsx")["rows"] == _read(_products())["rows"]


@pytest.mark.parametrize("text, day", [
    ("10.1.2026", date(2026, 1, 10)), ("1/10/2026", date(2026, 1, 10)), ("12/20/2026", AS_OF),
    ("20/12/2026", AS_OF), ("2026-12-20", AS_OF), ("Dec 20, 2026", AS_OF), ("25.12.2026", date(2026, 12, 25))])
def test_the_day_amazon_counted(text, day):
    assert _read(_terms(updated=text))["as_of"] == day


@pytest.mark.parametrize("raw, says", [
    (lambda: _terms(updated="27.12.2026"), "日期还没到：2026-12-27"),
    (lambda: _terms(updated="40.13.2026"), "日期看不懂"),
    (lambda: _terms().split(b"\n", 1)[1], "没有写是哪个细分市场"),
    (lambda: _terms().replace(b"Last updated on", b"x"), "没有写更新日期"),
    (lambda: _terms([]), "没有数据"),
    (lambda: _products(header=[h.replace("(USD)", "(EUR)") for h in PRODUCTS]), "价格是 EUR，不是 USD"),
    (lambda: _products(header=[h.replace(" (USD)", "") for h in PRODUCTS]), "看不出这份文件的价格"),
    (lambda: _products(header=[h.replace("Launch date", "Start") for h in PRODUCTS]), "缺少这些列：Launch date"),
    (lambda: _products(header=[h.replace("360", "90") for h in PRODUCTS]), "缺少这些列"),
    (lambda: _products(header=["商品名称", *PRODUCTS[1:2], *map(str, range(10))]), "语言换成 English"),
    (lambda: _terms(header=["Search term", *TERMS[1:7], "Search term"]), "重复的列"),
    (lambda: b"a,b\n1,2\n", "认不出这份文件"),
    (lambda: _products([_line(1, "0.6", 1), _line(2, "0.6", 1)]), "加起来超过 100%"),
    (lambda: _products([_line(1, "12", 1)]), "第 6 行：Click Share (Past 360 days)看不懂：12"),
    (lambda: _products([_line(1, "", 1, clicks=5)]), "Click Share (Past 360 days)是空的"),
    (lambda: _products([_line(1, "0.1", 1, clicks="1.5")]), "看不懂：1.5"),
    (lambda: _products([_line(1, "0.1", 1, price="abc")]), "看不懂：abc"),
    (lambda: _products([_line(1, "0.1", 1), _line(1, "0.1", 1)]), "第 7 行：「B000000001」出现了两次"),
    (lambda: _products([["x", "B1", *_line(1, "0.1", 1)[2:]]]), "ASIN 不对：B1"),
    (lambda: _products([[*_line(1, "0.1", 1)[:4], "soon", *_line(1, "0.1", 1)[5:]]]), "日期看不懂：soon"),
    (lambda: _terms([["Blender", *WORDS[0][1:]], ["blender ", *WORDS[0][1:]]]), "「blender」出现了两次"),
    (lambda: _terms([["", *WORDS[0][1:]]]), "Search term是空的"),
    (lambda: _terms([[f"w{n}", *WORDS[0][1:]] for n in range(5001)]), "最多 5000 行")])
def test_a_file_that_cannot_be_trusted_is_refused(fresh, raw, says):  # noqa: F811
    client = _client()
    idea = _add(client)
    assert says in _upload(client, idea, raw(), status=400)
    assert _listed(client)["market"] == idea["market"]


def test_all_or_nothing(fresh):  # noqa: F811
    client = _client()
    idea = _add(client)
    error = _upload(client, idea, _products(), _terms([["x", "many", "", "", "", "0.1", "", ""]]), status=400)
    assert "file1.csv" in error and "many" in error
    assert "有两份 Products 文件" in _upload(client, idea, _products(), _products(), status=400)
    assert "请选择文件" in _upload(client, idea, status=400)
    with db.session_scope() as session:
        assert session.query(DiscMarketRow).count() == 0


@pytest.mark.parametrize("launched, succeeded, says", [
    ("50", "", "两个数要一起填"), ("", "1", "两个数要一起填"), ("3", "4", "不能比上架的新品数还多"),
    ("1.5", "1", "上架的新品数要填整数"), ("-5", "x", "成功的新品数要填整数"), (True, 1, "要填整数")])
def test_strange_numbers_are_refused(fresh, launched, succeeded, says):  # noqa: F811
    client = _client()
    idea = _add(client)
    assert says in _numbers(client, idea, launched, succeeded, 400)
    assert _listed(client)["market"] == idea["market"]


# ---- access and settings -------------------------------------------------------------------------
def test_ideas_belong_to_one_company(fresh):  # noqa: F811
    mine, other = _client(), _client("b@example.com")
    idea = _add(mine)
    _upload(mine, idea, _products(), _terms())
    before = _listed(mine)["market"]
    _upload(other, idea, _terms(), status=404)
    _numbers(other, idea, 50, 1, 404)
    _ok(other.delete(f"{URL}/{idea['id']}/market"), 404)
    theirs = _add(other)
    assert theirs["market"]["started"] is False
    assert _listed(mine)["market"] == before
    nobody = app.app.test_client()
    assert nobody.post(f"{URL}/{idea['id']}/market").status_code == 401
    assert nobody.delete(f"{URL}/{idea['id']}/market").status_code == 401
    assert nobody.post(f"{URL}/{idea['id']}/launches", json={}).status_code == 401


@pytest.mark.parametrize("old, new", [
    ("  floor_pct: 10 ", "  floor_pct: 100 "), ("  min_new: 3 ", "  other: 3 "),
    ("link: https://sellercentral.amazon.com", "link: https://example.com"),
    ("    searches: [", "    volume: ["), ("    brand: [Brand]", "    brand: [ASIN]"),
    ('niche_line: "Niche Name:"\n', "")])
def test_broken_pack_stops_the_start(monkeypatch, tmp_path, old, new):
    disc_market.validate_pack()
    with open(os.path.join(acq_costs.PACKS_DIR, "amazon_niche.yaml"), encoding="utf-8") as fh:
        text = fh.read()
    assert old in text
    (tmp_path / "amazon_niche.yaml").write_text(text.replace(old, new, 1), encoding="utf-8")
    monkeypatch.setattr(acq_costs, "PACKS_DIR", str(tmp_path))
    with pytest.raises(acq_costs.PackError):
        disc_market.validate_pack()
