"""
test_chat_files.py — 聊天 (/chat): files dropped into the chat.

  - Every kind of file the app reads anywhere is told apart by its columns. Reports are read
    here, finance exports, photos and the files of 发现新品 are work of their own
    (test_chat_work.py), reviews are named, and anything else is refused.
  - All files of one drop are stored, or none: also when the last one fails while it is stored.
  - What a file leaves out is asked, one question at a time, and nothing is stored before.
  - A cost sheet shows which saved figures it would change before it changes them.
  - The answer says what was read and what is different now, and matches the pages.
  - No model, no key; the name of a file never reaches the model of a later question.

Network-free, no real model. Run from the project root:

    .venv/bin/python -m pytest tests/test_chat_files.py -v
"""
import io
import json
import os
import random
import sys
from datetime import timedelta

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import (acq_costs, acq_drafts, acq_writer, chat, chat_agent,  # noqa: E402
                        chat_facts, chat_files, db, model_keys, operator_items, providers)
from agent_team.models import (AcqCreatorOrder, AcqDraft, AcqProduct, AcqSearchTerm,  # noqa: E402
                               AcqTraffic, Run)
from tests import test_acquisition as costs  # noqa: E402
from tests import test_acquisition_ads as ads  # noqa: E402
from tests import test_acquisition_creators as creators  # noqa: E402
from tests import test_acquisition_traffic as traffic  # noqa: E402
from tests import test_discover_ideas as ideas  # noqa: E402
from tests import test_discover_market as market  # noqa: E402
from tests import test_discover_trends as trends  # noqa: E402
from tests import test_file_pickup as pickup  # noqa: E402
from tests.test_chat import key, new  # noqa: E402, F401
from tests.test_file_pickup import shop  # noqa: E402, F401

RULES = chat_facts.pack()["rules"]
TODAY = operator_items.business_today()


def _terms(*lines, name="terms.csv", header=ads.OLD, **kw):
    return name, ads._csv(header, [*lines, ads.TAIL], **kw)


def _bad(name="bad.csv"):
    """An ad report with a word where a number should be."""
    line = ads._line("mat", 9, 1)
    line[9] = "many"
    return name, ads._csv(ads.OLD, [line, ads.TAIL])


def _adverts(*rows):
    return "products.csv", ads._csv(ads.PRODUCTS, rows or [ads._advert()])


def _sheet(cost=6, *, code="B0ABCD1234", price=25, name="costs.xlsx"):
    return name, costs._xlsx(["Amazon", code, "", "USD", price, cost, 4.25, 15, 5])


def _visits(sessions, units, name="BusinessReport.csv", **kw):
    return name, traffic._csv(traffic.TRAFFIC, [traffic._row(sessions, units, **kw)])


def _searched(name="sqp.csv", first=("ASIN or Product=[\"B0ABCD1234\"]",)):
    return name, traffic._csv(traffic.QUERIES, [
        traffic._query("yoga mat", (1000, 90), (90, 9), (9, 1))], first)


def _orders(count=12, name="orders.csv", columns=creators.COLUMNS, **kw):
    return name, creators._csv(creators._orders("jane", count, **kw) + creators._new(), columns)


def _drop(client, *files, chat=None, answers=None, saved=(), status=200):
    data = {"files": [(io.BytesIO(raw), name) for name, raw in files],
            "answers": answers if isinstance(answers, str) else json.dumps(answers or {})}
    if chat is not None:
        data["chat"] = str(chat)
    if saved:
        data["saved_on"] = list(saved)
    r = client.post("/api/chat/files", data=data)
    assert r.status_code == status, r.get_json()
    return r.get_json()


def _answer(got):
    return got["turns"][-1]["answer"]


def _asked(got):
    assert set(got) == {"ask"}
    return got["ask"]


def _stored():
    """How many rows of each kind there are."""
    with db.session_scope() as s:
        return {T.__name__: s.query(T).count() for T in (
            AcqProduct, AcqSearchTerm, AcqTraffic, AcqCreatorOrder, AcqDraft)}


NOTHING = dict.fromkeys(("AcqProduct", "AcqSearchTerm", "AcqTraffic", "AcqCreatorOrder",
                         "AcqDraft"), 0)


# ---------------------------------------------------------------------------
# What a file is
# ---------------------------------------------------------------------------
def _every_kind():
    papers, table = pickup.papers(20, 1), lambda rows: ("x.csv", pickup.table(rows))
    return {
        "costs": _sheet(), "ads": _terms(ads._line("mat", 9, 1)), "products": _adverts(),
        "traffic": _visits(900, 60), "queries": _searched(), "orders": _orders(),
        "平台结算单": table(pickup.platform(5, 1)), "平台结算单 ": table(pickup.amazon(5, 1)),
        "银行流水": table(pickup.bank(5, 1)), "账本": table(pickup.ledger(5, 1)),
        "应收发票台账": table(pickup.unpaid()), "回款记录": table(pickup.received()),
        "客户主数据": table(pickup.CUSTOMERS), "订单/合同": table(papers["orders"]),
        "报关单": table(papers["customs"]), "发票": table(papers["invoices"]),
        "收款/结汇": table(papers["receipts"]), "进项发票": table(pickup.purchases(5, 1)),
        "市场检查": ("Products.csv", market._products()),
        "市场检查 ": ("Terms.csv", market._terms()),
        "需求走势": ("multiTimeline.csv", trends._csv({"blender": [50] * 260})),
        "热门搜索": (ideas.NEW, ideas._new(("portable blender", 90, "250%"))),
        "买家评论": ("reviews.csv", "评论,星级\n很好用 does not slip,5\n".encode()),
        "图片": ("photo.PNG", b"\x89PNG"),
    }


WORK = {"市场检查": "niche", "需求走势": "trend", "热门搜索": "rising", "图片": "photo"}


def test_every_file_of_the_app_is_told_apart(shop):
    for what, (name, raw) in _every_kind().items():
        got = chat_files._recognise(shop.cid, name, raw)
        if what in chat_files.LABELS:
            assert got == {"kind": what}
        elif what == "买家评论":
            assert got == {"elsewhere": ("titles", what)}
        elif what.strip() in WORK:
            assert got == {"kind": WORK[what.strip()]}
        else:
            assert got["kind"] == "finance" and what.strip() in got["words"], (what, got)


@pytest.mark.parametrize("name, raw, why", [
    ("notes.csv", b"a,b\n1,2\n", "认不出这份文件"), ("empty.csv", b"", "认不出这份文件"),
    ("plan.pdf", b"%PDF-1.7", "只能读 Excel 或 CSV"), ("noname", b"a,b", "只能读 Excel 或 CSV"),
    ("broken.xlsx", b"PK\x03\x04nothing", "打不开"), ("old.xls", b"\xd0\xcf\x11\xe0", "另存为 .xlsx"),
    ("tool.csv", b"MZ\x90\x00", "可执行程序")])
def test_a_file_that_is_nothing_of_the_app_is_refused(new, name, raw, why):
    assert why in _drop(new, (name, raw), status=400)["error"]
    assert _stored() == NOTHING


def test_a_file_for_another_page_is_named_and_not_read(new):
    reviews = "reviews.csv", "评论,星级\n很好用 does not slip,5\n".encode()
    a = _answer(_drop(new, reviews, _sheet()))
    assert [r["label"] for r in a["read"]] == ["产品成本表"]
    assert [(o["name"], o["link"]["href"]) for o in a["others"]] == [
        ("reviews.csv", "/studio/listing")]
    assert "买家评论" in a["others"][0]["text"] and "没有读" in a["others"][0]["text"]
    a = _answer(_drop(new, reviews))
    assert not a["read"] and not a["topics"] and not a["changes"] and len(a["others"]) == 1


# ---------------------------------------------------------------------------
# What it says
# ---------------------------------------------------------------------------
def test_a_first_report_is_read_and_shown_without_a_model(new, monkeypatch):
    monkeypatch.setattr(acq_writer, "router", lambda *a: pytest.fail("a model was asked"))
    _drop(new, _sheet())
    got = _drop(new, _terms(ads._line("yoga mat", 40, 0), ads._line("good mat", 40, 12)), _adverts())
    a = _answer(got)
    assert got["turns"][-1]["question"] == "上传文件：terms.csv、products.csv"
    assert [(r["label"], r["names"]) for r in a["read"]] == [
        ("搜索词报告", ["terms.csv"]), ("推广的商品报告", ["products.csv"])]
    assert a["read"][0]["text"] == f"3 行，{ads.SETTLED} 到 {ads.END}。"
    # The report is the one the ready-made question gives, and it can be answered.
    ready = new.post("/api/chat/ready", json={"topic": "ads"}).get_json()
    assert a["topics"] == ready["turns"][-1]["answer"]["topics"]
    assert a["changes"] == []               # there was nothing to compare with
    with db.session_scope() as s:
        assert s.query(Run).count() == 0    # nothing was spent
    assert "state" not in json.dumps(a["topics"])


def test_it_says_what_a_new_report_changed(new):
    _drop(new, _sheet())
    first = _drop(new, _terms(ads._line("yoga mat", 40, 0), ads._line("cheap mat", 60, 3),
                              ads._line("sold mat", 60, 9)), _adverts())
    a = _answer(_drop(new, _terms(ads._line("yoga mat", 40, 0), ads._line("cheap mat", 60, 0),
                                  ads._line("sold mat", 60, 6), ads._line("new mat", 60, 0)),
                      chat=first["id"]))
    line, = a["changes"]
    assert line.startswith("Amazon 广告词：新增 1 个要处理的：new mat（停投）。")
    assert "cheap mat（降价 → 停投）" in line and "yoga mat" not in line
    again = _answer(_drop(new, _terms(ads._line("yoga mat", 40, 0), ads._line("cheap mat", 60, 0),
                                      ads._line("sold mat", 60, 6), ads._line("new mat", 60, 0))))
    assert again["changes"] == ["Amazon 广告词：没有变化。"]


def test_an_older_file_says_that_it_changed_nothing(new):
    _drop(new, _sheet())
    _drop(new, _terms(ads._line("yoga mat", 40, 0)), _adverts())
    old = "old.csv", ads._csv(ads.OLD, [ads._line("yoga mat", 10, 5)])     # ends a week earlier
    a = _answer(_drop(new, old))
    assert "没有改动" in a["read"][0]["text"] and a["changes"] == ["Amazon 广告词：没有变化。"]
    assert ads._terms(new)["yoga mat"]["clicks"] == 40


def test_a_cost_sheet_also_says_what_it_moves_in_the_ads(new):
    _drop(new, _terms(ads._line("yoga mat", 40, 0)), _adverts())
    a = _answer(_drop(new, _sheet()))
    assert a["changes"] == ["Amazon 广告词：新增 1 个要处理的：yoga mat（停投）。"]
    a = _answer(_drop(new, _sheet(14), answers={"costs": "yes"}))
    assert "每单最多花 US$6.00 → 利润不够" in a["changes"][0]
    # The searches leave the list because the whole product should not be advertised at all.
    assert "yoga mat" in a["changes"][1] and "先停掉 B0ABCD1234 的广告" in a["changes"][1]


def test_nothing_judged_is_not_nothing_to_do(new):
    topic, = _answer(_drop(new, _terms(ads._line("yoga mat", 40, 0)), _adverts()))["topics"]
    assert topic["headline"] == "搜索词还没有判断，原因写在下面。"
    assert "B0ABCD1234 还没填好成本" in topic["notes"][0]
    period = "/".join(map(str, traffic.NOW))
    topic, = _answer(_drop(new, _visits(900, 60), answers={"period:0": period}))["topics"]
    assert any("产品成本表里还没有 Amazon 商品" in n for n in topic["notes"])


def test_the_day_a_file_was_saved_reaches_the_reader(new):
    _drop(new, _sheet())
    _drop(new, _terms(ads._line("mat", 9, 1)), _adverts(), saved=[str(TODAY), str(TODAY)])
    with db.session_scope() as s:
        assert {json.loads(m)["saved_on"] for (m,) in s.query(AcqSearchTerm.market_json)} == {
            str(TODAY)}


# ---------------------------------------------------------------------------
# What a file leaves out
# ---------------------------------------------------------------------------
def test_traffic_reports_ask_for_their_dates_one_after_the_other(new):
    _drop(new, _sheet())
    before = _stored()
    files = [_visits(1000, 40, "now.csv"), _visits(2000, 160, "was.csv")]
    q = _asked(_drop(new, *files))
    now, was = ("/".join(map(str, p)) for p in (traffic.NOW, traffic.WAS))
    assert "now.csv" in q["text"] and q["dates"] and [o["value"] for o in q["options"]] == [now, was]
    given = {q["key"]: now}
    q = _asked(_drop(new, *files, answers=given))
    assert "was.csv" in q["text"] and [o["value"] for o in q["options"]] == [was]   # one is taken
    assert _stored() == before
    a = _answer(_drop(new, *files, answers={**given, q["key"]: was}))
    assert "访客减少" in a["topics"][0]["headline"] and _stored()["AcqTraffic"] == 2


@pytest.mark.parametrize("period, why", [
    ("2026-12-01", "请填写报告的开始日期和结束日期"), ("x/y", "请填写报告的开始日期和结束日期"),
    (f"{TODAY}/{TODAY - timedelta(days=30)}", "结束日期早于开始日期"),
    (f"{TODAY - timedelta(days=27)}/{TODAY}", "还没过完"), ("2026-01-01/2026-01-02", "天")],
    ids=["one-day-only", "no-dates", "ends-before-it-starts", "not-over-yet", "too-short"])
def test_dates_that_cannot_be_right_are_refused(new, period, why):
    assert why in _drop(new, _visits(9, 1), answers={"period:0": period}, status=400)["error"]
    assert _stored() == NOTHING


def test_two_reports_cannot_be_of_the_same_dates(new):
    now = "/".join(map(str, traffic.NOW))
    got = _drop(new, _visits(1000, 40), _visits(2000, 160), status=400,
                answers={"period:0": now, "period:1": now})
    assert "两份一样的报告" in got["error"] and _stored() == NOTHING


def test_a_search_query_report_asks_which_product_and_then_when(new):
    assert "先在「产品成本表」" in _drop(new, _searched(first=None), status=400)["error"]
    _drop(new, _sheet())
    q = _asked(_drop(new, _searched(first=None)))
    assert q["key"] == "product:0" and [o["value"] for o in q["options"]] == ["B0ABCD1234"]
    q2 = _asked(_drop(new, _searched(first=None), answers={q["key"]: "B0ABCD1234"}))
    assert q2["key"] == "period:0"
    a = _answer(_drop(new, _searched(first=None), answers={
        q["key"]: "B0ABCD1234", q2["key"]: "/".join(map(str, traffic.NOW))}))
    assert "B0ABCD1234 的 1 个搜索词" in a["read"][0]["text"]


def test_a_report_that_states_its_dates_is_not_asked(new):
    _drop(new, _sheet())
    first = ("ASIN or Product=[\"B0ABCD1234\"]", f"Select week=[\"{traffic.NOW[0]}\"",
             f"\"{traffic.NOW[1]}\"]")
    assert _answer(_drop(new, _searched(first=first)))["read"][0]["label"] == "搜索查询报告"


def test_one_answer_gives_all_files_of_a_kind_their_currency(new):
    columns = [c for c in creators.COLUMNS if c != "Currency"]
    files = [_orders(12, "may.csv", columns), _orders(3, "june.csv", columns)]
    _drop(new, ("t.xlsx", costs._xlsx(["TikTok Shop", creators.ITEM, "", "GBP", 25, 6, 4.25, 15, 5])))
    q = _asked(_drop(new, *files))
    assert "may.csv、june.csv" in q["text"] and q["options"][0]["value"] == "GBP"   # the one in use
    assert len(q["options"]) == len(acq_costs.sheet_pack()["currencies"])
    _drop(new, *files, answers={q["key"]: "XXX"}, status=400)
    assert _stored()["AcqCreatorOrder"] == 0
    a = _answer(_drop(new, *files, answers={q["key"]: "GBP"}))
    assert a["read"][0]["names"] == ["may.csv", "june.csv"]
    with db.session_scope() as s:
        assert {c for (c,) in s.query(AcqCreatorOrder.currency)} == {"GBP"}


def test_ads_without_a_currency_ask_too(new):
    header, rows = ads._without(ads.OLD, ads._line("mat", 9, 1), "Currency")
    file = "terms.csv", ads._csv(header, rows)
    q = _asked(_drop(new, file))
    assert q["key"] == "currency:ads" and _stored() == NOTHING
    assert _answer(_drop(new, file, answers={q["key"]: "EUR"}))["read"][0]["label"] == "搜索词报告"


def test_a_question_finds_its_file_behind_files_for_other_pages(new):
    files = [("reviews.csv", "评论\n很好用\n".encode()),
             ("bank.csv", pickup.table(pickup.bank(5, 1))), _visits(1000, 40)]
    q = _asked(_drop(new, *files))
    a = _answer(_drop(new, *files, answers={q["key"]: q["options"][0]["value"]}))
    assert [r["label"] for r in a["read"]] == ["流量报告"] and len(a["others"]) == 2


def test_a_real_fault_is_told_before_anything_is_asked(new):
    columns = [c for c in creators.COLUMNS if c != "Currency"]
    got = _drop(new, _orders(3, columns=columns), _bad(), status=400)
    assert "点击量不是数字：many" in got["error"] and _stored() == NOTHING


# ---------------------------------------------------------------------------
# The cost sheet
# ---------------------------------------------------------------------------
def test_a_cost_sheet_shows_what_it_would_change_first(new):
    _drop(new, _sheet(6))                                   # a new product needs no question
    q = _asked(_drop(new, _sheet(7, price=26)))
    assert "2 个数" in q["text"] and [o["value"] for o in q["options"]] == ["yes"]
    assert any("商品成本 6.00 → 7" in line for line in q["lines"]), q["lines"]
    assert _drop(new, _sheet(6))["turns"]                   # the same again changes nothing
    with db.session_scope() as s:
        assert s.query(AcqProduct).one().product_cost == 6
    a = _answer(_drop(new, _sheet(7, price=26), answers={q["key"]: "yes"}))
    assert a["read"][0]["text"] == "新增 0 个商品，更新 1 个。"
    with db.session_scope() as s:
        assert s.query(AcqProduct).one().product_cost == 7


def test_a_long_list_of_changes_is_cut_and_counted(new):
    rows = [["Amazon", f"B0ABCD{i:04}", "", "USD", 25, 6, 4.25, 15, 5] for i in range(12)]
    _drop(new, ("a.xlsx", costs._xlsx(*rows)))
    q = _asked(_drop(new, ("a.xlsx", costs._xlsx(*[[*r[:5], 7, *r[6:]] for r in rows]))))
    most = RULES["file_changes"]
    assert len(q["lines"]) == most + 1 and q["lines"][-1] == f"还有 {12 - most} 处没有列出。"


# ---------------------------------------------------------------------------
# All or nothing
# ---------------------------------------------------------------------------
def test_one_bad_file_keeps_all_of_them_out(new):
    got = _drop(new, _sheet(), _terms(ads._line("mat", 9, 1)), ("notes.csv", b"a,b\n1,2\n"),
                status=400)
    assert "notes.csv" in got["error"] and "所有文件都没有保存" in got["error"]
    assert _stored() == NOTHING


def test_a_failure_while_storing_takes_everything_back(new):
    now, was = ("/".join(map(str, p)) for p in (traffic.NOW, traffic.WAS))
    _drop(new, _visits(1000, 40), answers={"period:0": now})
    before = _stored()
    # The last file is in another currency, which only shows when it meets the stored ones.
    got = _drop(new, _sheet(), _terms(ads._line("mat", 9, 1)), _visits(900, 30, sign="€"),
                answers={"period:2": was}, status=400)
    assert "销售额是 €" in got["error"] and _stored() == before
    # The same file under other dates is a slip of the seller.
    got = _drop(new, _sheet(), _visits(1000, 40), answers={"period:1": was}, status=400)
    assert "已经按" in got["error"] and _stored() == before


def test_a_question_takes_back_what_was_stored_before_it(new):
    _drop(new, _sheet(6))
    before = _stored()
    _asked(_drop(new, _terms(ads._line("mat", 9, 1)), _sheet(7)))
    assert _stored() == before


def test_random_drops_are_stored_whole_or_not_at_all(new):
    rnd, columns = random.Random(7), [c for c in creators.COLUMNS if c != "Currency"]
    now = "/".join(map(str, traffic.NOW))
    for turn in range(40):
        files = rnd.sample([
            _sheet(rnd.choice([6, 7])), _terms(ads._line(f"mat {turn}", 40, 0)), _adverts(),
            _visits(1000 + turn, 40), _orders(3, columns=rnd.choice([creators.COLUMNS, columns])),
            ("notes.csv", b"a,b\n1,2\n"), ("bank.csv", pickup.table(pickup.bank(5, 1))),
            _bad()], rnd.randint(1, 4))
        answers = {k: v for k, v in {
            "costs": "yes", "currency:orders": "USD",
            **{f"period:{i}": now for i in range(len(files))}}.items() if rnd.random() < .7}
        before = _stored()
        r = new.post("/api/chat/files", data={
            "files": [(io.BytesIO(raw), name) for name, raw in files],
            "answers": json.dumps(answers)})
        got = r.get_json()
        assert r.status_code in (200, 400), got
        if r.status_code == 200 and "ask" not in got:
            read = sum(len(x["names"]) for x in _answer(got)["read"])
            assert read + len(_answer(got)["others"]) == len(files)
            assert _stored()["AcqDraft"] == before["AcqDraft"] + 1
        else:
            assert _stored() == before


def test_the_same_file_twice_counts_once(new):
    _, raw = _sheet()
    a = _answer(_drop(new, ("a.xlsx", raw), ("b.xlsx", raw)))
    assert len(a["read"]) == 1 and "和「a.xlsx」的内容一样" in a["others"][0]["text"]
    assert "一次只能传一份产品成本表" in _drop(
        new, _sheet(6), _sheet(7, name="b.xlsx"), status=400)["error"]


# ---------------------------------------------------------------------------
# The chat around it
# ---------------------------------------------------------------------------
def test_a_drop_joins_the_chat_and_belongs_to_the_account(new):
    first = new.post("/api/chat/ready", json={"topic": "costs"}).get_json()
    got = _drop(new, _sheet(), chat=first["id"])
    assert got["id"] == first["id"] and len(got["turns"]) == 2
    home = new.get("/api/chat").get_json()
    assert [c["id"] for c in home["chats"]] == [first["id"]]
    other, before = ads._client("b@example.com"), _stored()
    _drop(other, _sheet(), chat=first["id"], status=404)
    assert _stored() == before                      # and the file was not stored either
    assert app.app.test_client().post("/api/chat/files").status_code == 401


def test_a_drop_waits_for_the_answer_before_it(new):
    first = new.post("/api/chat/ready", json={"topic": "costs"}).get_json()
    with db.session_scope() as s:
        s.query(AcqDraft).update({"state": "writing"})
    _drop(new, _sheet(), chat=first["id"], status=409)
    assert _stored()["AcqProduct"] == 0


def test_what_the_page_sends_is_checked(new):
    for answers in ("[1]", "{", '{"costs": 1}'):
        _drop(new, _sheet(), answers=answers, status=400)
    assert "选择文件" in _drop(new, status=400)["error"]
    assert "最多传" in _drop(new, *[(f"{i}.csv", b"a") for i in range(RULES["files"] + 1)],
                          status=400)["error"]
    _drop(new, _sheet(), chat="x", status=400)
    assert _stored() == NOTHING


def test_the_name_of_a_file_does_not_reach_the_model(new, key):
    first = _drop(new, _sheet(name="Bruce private margins.xlsx"))
    with db.session_scope() as s:
        company_id = s.query(AcqDraft.company_id).first()[0]
    with providers.own_keys(model_keys.of(company_id)):
        job = chat.begin(company_id, "哪些要先改？", first["id"])
    seen = json.dumps(job["history"], ensure_ascii=False)
    assert "private" not in seen and "读入了：产品成本表" in seen
    assert chat_agent.plain(_answer(first)).startswith("（读入了：产品成本表）")


def test_what_was_read_is_kept_with_the_chat(new):
    first = _drop(new, _sheet())
    with db.session_scope() as s:
        body = acq_drafts.read(s.query(AcqDraft).one().body)
    assert body["kind"] == chat_files.FILE and "state" not in body["topics"][0]
    assert new.get(f"/api/chat/{first['id']}").get_json()["turns"] == first["turns"]
