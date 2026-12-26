"""
test_chat_work.py — 聊天 (/chat): working from the chat.

  - Five more topics (titles, pictures, creator messages, finance, new products) say what their
    pages say, and carry a button for the work. A button names a piece of work and starts nothing.
  - Finance files dropped together are run without a model: every check that has all its files,
    and no other. What would make a result wrong without looking wrong is asked first.
  - Photos and the files of 发现新品 go to the product or idea the seller names.
  - An answer can be saved as a PDF by the account it belongs to.

Network-free, no real model. Run from the project root:

    .venv/bin/python -m pytest tests/test_chat_work.py -v
"""
import io
import json
import os
import random
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import (acq_drafts, acq_writer, chat_agent, chat_facts, chat_work,  # noqa: E402
                        db, file_pickup, metrics_store, operator_items, providers)
from agent_team.models import (RUN_SUCCEEDED, AcqDraft, DiscCandidate, DiscTrendPoint,  # noqa: E402
                               OperatorItem, Run)
from tests import test_acquisition_ads as ads  # noqa: E402
from tests import test_acquisition_outreach as outreach  # noqa: E402
from tests import test_acquisition_pictures as pictures  # noqa: E402
from tests import test_acquisition_traffic as traffic  # noqa: E402
from tests import test_chat as chat_tests  # noqa: E402
from tests import test_discover_ideas as ideas  # noqa: E402
from tests import test_discover_market as market  # noqa: E402
from tests import test_discover_trends as trends  # noqa: E402
from tests import test_file_pickup as pickup  # noqa: E402
from tests.test_chat import _ask, _last, _ready, client, key, new, use  # noqa: E402, F401
from tests.test_chat_files import _answer, _asked, _drop, _visits  # noqa: E402
from tests.test_file_pickup import shop  # noqa: E402, F401

TODAY = operator_items.business_today()


@pytest.fixture(autouse=True)
def no_model(monkeypatch):
    """A test that wants a model says so with `use`, which comes later."""
    monkeypatch.setattr(acq_writer, "router", lambda listener: pytest.fail("no model here"))


def _report(client, topic):
    (report,) = _last(_ready(client, topic))["answer"]["topics"]
    return report


def _items(report):
    return {i["name"]: i for i in report["items"]}


def _figures(item):
    return {f["label"]: f["value"] for f in item["figures"]}


def _photo(name="mat.jpg", **kw):
    return name, pictures.as_file(pictures.drawn(**kw))


def _table(name, rows):
    return name, pickup.table(rows)


def _studio(client, name="Yoga mat", platform="amazon"):
    r = client.post("/api/studio/products", json={"platform": platform, "name": name})
    assert r.status_code == 200, r.get_json()
    return r.get_json()["product_id"]


def _runs():
    with db.session_scope() as s:
        return [(r.kind, r.status, r.total_cost_yuan or 0) for r in s.query(Run).order_by(Run.id)
                if r.kind != "acq_draft"]


# ---------------------------------------------------------------------------
# Reports with a button
# ---------------------------------------------------------------------------
def test_titles_follow_the_page_and_name_their_work(client):
    report = _report(client, "titles")
    (item,) = report["items"]
    assert item["verdict"] == "还没写" and report["count"] == 0
    assert item["work"] == {"kind": "listing", "label": "写标题和文案", "platform": "amazon",
                            "product_id": ads.PRODUCT["product_id"]}
    with db.session_scope() as s:                       # asking wrote nothing but the answer
        assert {d.kind for d in s.query(AcqDraft)} == {"chat"}

    # Buyers look and do not buy: 流失诊断 says the text, and both reports lead there.
    for name, period, units in (("now", traffic.NOW, 20), ("was", traffic.WAS, 90)):
        q = _asked(_drop(client, _visits(1000, units, name=f"{name}.csv")))
        _answer(_drop(client, _visits(1000, units, name=f"{name}.csv"),
                      answers={q["key"]: "/".join(map(str, period))}))
    (lost,) = _report(client, "buyers")["items"]
    assert lost["verdict"] == "转化下降" and lost["work"]["kind"] == "listing"
    report = _report(client, "titles")
    assert report["items"][0]["verdict"] == "建议改" and report["count"] == 1
    r = client.post("/api/acquisition/actions", json={"keys": [lost["key"]], "decision": "declined"})
    assert r.status_code == 200, r.get_json()
    assert _report(client, "titles")["count"] == 0      # the seller has answered that advice


@pytest.mark.parametrize("state, verdict, label", [
    ("saved", "填了资料，还没写", "写标题和文案"), ("writing", "正在写", "看进度"),
    ("draft", "有新文案", "看新文案"), ("used", "已上线", "再写一版")])
def test_a_title_says_how_far_it_is(client, state, verdict, label):
    code = ads.PRODUCT["product_id"]
    r = client.post(f"/api/acquisition/listing/{code}", data={"title": "Yoga mat", "facts": "6 mm"})
    assert r.status_code == 200, r.get_json()
    with db.session_scope() as s:
        row = s.query(AcqDraft).filter_by(kind="listing").one()
        row.state = state
        row.body = acq_drafts.write({"title": "x"}) if state != "saved" else None
        row.used_at = row.updated_at if state == "used" else None
    report = _report(client, "titles")
    assert (report["items"][0]["verdict"], report["items"][0]["work"]["label"]) == (verdict, label)
    assert report["count"] == (state == "draft")


def test_pictures_count_what_each_store_can_have(new):
    mat, cup = _studio(new), _studio(new, "Cup", "tiktok")
    report = _report(new, "pictures")
    assert report["count"] == 2 and "2 个商品还没有照片" in report["headline"]
    r = new.post(f"/api/acquisition/pictures/amazon/{mat}/photos", data={
        "photo": (io.BytesIO(_photo()[1]), "mat.jpg")})
    assert r.status_code == 200, r.get_json()
    report = _report(new, "pictures")
    assert report["count"] == 1 and [i["name"] for i in report["items"]] == ["Cup", "Yoga mat"]
    done = _items(report)["Yoga mat"]
    assert _figures(done)["照片"] == "1 张" and done["work"]["product_id"] == mat
    page = new.get(f"/api/acquisition/pictures/product?platform=amazon&product_id={mat}").get_json()
    for one in page["stores"]:
        assert _figures(done)[f"{one['label']} 能做"] == f"{len(one['pictures'])} 张"
    assert _items(report)["Cup"]["work"]["product_id"] == cup


def test_messages_say_whom_to_write_to(new):
    assert _report(new, "messages")["work"]["kind"] == "outreach"
    outreach._product(new)
    outreach._facts(new)
    outreach._add(new, "yogajane\nfit.tom secret note")
    report = _report(new, "messages")
    assert report["count"] == 2 and report["headline"] == "今天要联系 2 位达人：发邀请 2 个。"
    assert set(_items(report)) == {"@yogajane", "@fit.tom"}
    assert "secret note" not in json.dumps(report, ensure_ascii=False)
    outreach._sent(new)
    report = _report(new, "messages")
    assert report["count"] == 1 and set(_items(report)) == {"@fit.tom"}


def test_ideas_say_what_the_list_says(new):
    idea = market._add(new)
    report = _report(new, "ideas")
    (item,) = report["items"]
    assert item["name"] == idea["name"] and item["verdict"] == idea["verdict"]["label"]
    assert item["why"] == " ".join(idea["verdict"]["reasons"])
    assert report["work"]["kind"] == "ideas" and item["key"] is None


def test_every_button_has_a_card_on_the_page():
    with open(os.path.join(ROOT, "frontend/js/views/chat.js"), encoding="utf-8") as fh:
        page = fh.read()
    for kind in (chat_facts.LISTING, chat_facts.PICTURES, chat_facts.OUTREACH, chat_facts.IDEAS):
        assert f"  {kind}: " in page, kind


# ---------------------------------------------------------------------------
# Finance files
# ---------------------------------------------------------------------------
PAIR = (_table("平台.csv", pickup.platform(20, 1)), _table("银行.csv", pickup.bank(20, 0, skip=(9,))))


def test_two_files_give_a_reconciliation_without_a_model(shop):  # noqa: F811
    c = shop.client()
    a = _answer(_drop(c, *PAIR))
    (line,), (report,) = a["read"], a["topics"]
    assert line["label"] == "对账" and line["names"] == ["平台.csv", "银行.csv"] and not a["others"]
    assert _runs() == [("recon", RUN_SUCCEEDED, 0)]
    with db.session_scope() as s:
        run = s.query(Run).filter_by(kind="recon").one()
        assert line["link"]["href"] == f"/cross-border/recon/{run.id}"
        run_id, path = run.id, run.report_path
        assert s.query(OperatorItem).count() == report["count"] == 1
    result = c.get(f"/api/recon/result/{run_id}").get_json()
    for label in ("应收", "到账", "未解释差异"):
        assert f"{label} ¥{result['summary'][label]:,.2f}" in line["text"]
    assert "没有调用模型" in result["final_report"] and "自动收取文件" not in result["final_report"]
    assert path.startswith(f"chat-{shop.cid}-")
    assert report["headline"] == "1 件事要处理：对账 1 件。"
    # The same through the ready-made question, and the thing itself by its name.
    assert _report(c, "finance")["items"] == report["items"]
    ref = operator_items.list_items(shop.cid)[0]["ref"]
    named = chat_facts.look(shop.cid, "finance", ref)
    assert [i["where"] for i in named["items"]] == [ref]


def test_what_changed_is_told_the_next_time(shop):  # noqa: F811
    c = shop.client()
    _drop(c, *PAIR)
    a = _answer(_drop(c, _table("p2.csv", pickup.platform(20, 1)),
                      _table("b2.csv", pickup.bank(20, 0))))       # the payout has come
    assert a["changes"] == ["财务核对：1 个不在要处理的清单里了：" + a["changes"][0].split("：")[2]]
    assert a["topics"][0]["count"] == 0 and "没有要处理" in a["topics"][0]["headline"]


def test_a_file_alone_waits_for_the_others(shop):  # noqa: F811
    a = _answer(_drop(shop.client(), PAIR[1]))
    assert not a["read"] and not a["topics"] and _runs() == []
    assert "银行流水" in a["others"][0]["text"] and "对账还缺平台结算单" in a["others"][0]["text"]


def test_every_check_with_all_its_files_is_run(shop):  # noqa: F811
    papers = pickup.papers(20, 1)
    files = [_table(f"{k}.csv", rows) for k, rows in papers.items()]
    a = _answer(_drop(shop.client(), *files, _table("进项.csv", pickup.purchases(20, 1)),
                      _table("应收.csv", pickup.unpaid())))
    assert [r["label"] for r in a["read"]] == ["进项发票审核", "三流合一核验"]
    assert [o["name"] for o in a["others"]] == ["应收.csv"] and "回款记录" in a["others"][0]["text"]
    assert len(_runs()) == 2 and all(r[1:] == (RUN_SUCCEEDED, 0) for r in _runs())


def test_two_files_of_one_kind_are_not_mixed(shop):  # noqa: F811
    a = _answer(_drop(shop.client(), *PAIR, _table("银行2.csv", pickup.bank(40, 21))))
    assert not a["read"] and _runs() == [] and len(a["others"]) == 3
    assert all("一次只能用一份同样的文件" in o["text"] for o in a["others"])


def test_files_of_other_days_are_asked_about(shop):  # noqa: F811
    c = shop.client()
    files = _table("p.csv", pickup.platform(20, 11)), _table("b.csv", pickup.bank(5, 1))
    q = _asked(_drop(c, *files))
    assert "没有一天是重叠的" in q["lines"][0] and _runs() == []
    _answer(_drop(c, *files, answers={q["key"]: "yes"}))
    assert len(_runs()) == 1


def test_a_file_used_last_time_is_missed(shop):  # noqa: F811
    c = shop.client()
    _answer(_drop(c, *PAIR, _table("账本.csv", pickup.ledger(20, 1))))
    q = _asked(_drop(c, *PAIR))
    assert "上次还用了账本" in q["lines"][0] and len(_runs()) == 1
    assert _answer(_drop(c, *PAIR, answers={q["key"]: "yes"}))["read"]


def test_receivables_count_for_the_day_the_file_was_saved(shop):  # noqa: F811
    c, day = shop.client(), TODAY.replace(day=1).isoformat()
    files = _table("应收.csv", pickup.unpaid()), _table("回款.csv", pickup.received(40))
    a = _answer(_drop(c, *files, saved=[day, day]))
    assert a["read"][0]["label"] == "应收账款" and "逾期总额 ¥" in a["read"][0]["text"]
    assert file_pickup._history(shop.cid)["ar"].as_of.isoformat() == day


def test_a_check_that_fails_is_told(shop, monkeypatch):  # noqa: F811
    def broken(*args, **kwargs):
        raise RuntimeError("<b>boom</b>")

    monkeypatch.setattr(pickup.settlement_orchestrator.settlement_engine, "run_settlement", broken)
    a = _answer(_drop(shop.client(), *PAIR))
    assert not a["read"] and not a["topics"]
    assert "对账没有算完" in a["others"][0]["text"] and _runs()[0][1] == "failed"


def test_finance_files_stay_with_their_account(shop):  # noqa: F811
    _answer(_drop(shop.client(), *PAIR))
    shop.store.create_account(name="b", email=pickup.B, password="password1")
    other = shop.client(pickup.B)
    assert _report(other, "finance")["found"] is False


def test_without_finance_data_it_says_what_to_bring(new):
    report = _report(new, "finance")
    assert any("对账：平台结算单、银行流水" in n for n in report["notes"])
    assert len(report["notes"]) == 1 + len(file_pickup.ROLES)


# ---------------------------------------------------------------------------
# Photos
# ---------------------------------------------------------------------------
def test_photos_go_to_the_product_the_seller_names(new):
    assert "先在「商品素材」里添加商品" in _drop(new, _photo(), status=400)["error"]
    mat, _cup = _studio(new), _studio(new, "Cup")
    q = _asked(_drop(new, _photo()))
    assert [o["label"] for o in q["options"]] == ["Yoga mat（Amazon）", "Cup（Amazon）"]
    files = _photo(), _photo("side.jpg", box=(200, 700, 1000, 1100), seed=4), ("broken.png", b"\x89PNG")
    a = _answer(_drop(new, *files, answers={q["key"]: q["options"][0]["value"]}))
    assert "2 张照片放到了「Yoga mat」" in a["read"][0]["text"]
    assert [o["name"] for o in a["others"]] == ["broken.png"]
    (item,) = a["topics"][0]["items"]
    assert item["work"]["product_id"] == mat and _figures(item)["照片"] == "2 张"
    # The same photo again is refused by name, and an answer for a product that is gone is asked again.
    a = _answer(_drop(new, _photo(), answers={q["key"]: q["options"][0]["value"]}))
    assert not a["read"] and "已经上传过" in a["others"][0]["text"]
    assert _asked(_drop(new, _photo(), answers={"photo": "amazon:B000000000"}))["key"] == "photo"


# ---------------------------------------------------------------------------
# 发现新品
# ---------------------------------------------------------------------------
def _points():
    with db.session_scope() as s:
        return s.query(DiscTrendPoint).count()


def test_a_trend_finds_its_idea_by_the_words(new):
    file = "multiTimeline.csv", trends._csv({"portable blender": [50] * 260})
    assert "不在任何候选商品的搜索词里" in _drop(new, file, status=400)["error"] and not _points()
    one = market._add(new, name="Blender", words="portable blender")
    a = _answer(_drop(new, file))
    assert _points() and [i["name"] for i in a["topics"][0]["items"]] == ["Blender"]
    market._add(new, name="Big blender", words="portable blender")
    q = _asked(_drop(new, file))
    assert {o["label"] for o in q["options"]} == {"Blender", "Big blender"}
    assert _answer(_drop(new, file, answers={q["key"]: f"idea:{one['id']}"}))["read"]


def test_a_niche_goes_to_the_idea_the_seller_names(new):
    files = ("Products.csv", market._products()), ("Terms.csv", market._terms())
    assert "先在「发现新品」里添加" in _drop(new, *files, status=400)["error"]
    idea = market._add(new)
    q = _asked(_drop(new, *files))
    assert "portable blender" in q["text"]
    a = _answer(_drop(new, *files, answers={q["key"]: str(idea["id"])}))
    assert a["read"][0]["names"] == ["Products.csv", "Terms.csv"] and a["topics"][0]["items"]
    with db.session_scope() as s:
        assert json.loads(s.query(DiscCandidate).one().market_json)["niche"] == "portable blender"


def test_a_list_of_rising_words_asks_for_its_category(new):
    file = ideas.NEW, ideas._new(("portable blender", 90, "250%"), ("ice maker", 50, "120%"))
    q = _asked(_drop(new, file))
    a = _answer(_drop(new, file, answers={q["key"]: q["options"][0]["value"]}))
    assert "2 个词" in a["read"][0]["text"] and a["topics"][0]["work"]["kind"] == "ideas"
    (kept,) = new.get("/api/acquisition/discover/ideas").get_json()["lists"]
    assert len(kept["words"]) == 2 and kept["state"] == "saved"       # nothing was sorted


# ---------------------------------------------------------------------------
# Everything together
# ---------------------------------------------------------------------------
def test_a_question_about_one_file_holds_back_all_of_them(shop):  # noqa: F811
    c = shop.client()
    _studio(c)
    files = [*PAIR, _photo(), _visits(1000, 40)]
    keys, answers = [], {}
    for _ in range(3):
        got = _drop(c, *files, answers=answers)
        if "ask" not in got:
            break
        assert _runs() == []
        with db.session_scope() as s:
            assert {d.kind for d in s.query(AcqDraft)} == {"product"}
        keys.append(got["ask"]["key"])
        answers[keys[-1]] = got["ask"]["options"][0]["value"]
    assert keys == ["period:3", "photo"]
    a = _answer(got)
    assert [r["label"] for r in a["read"]] == ["流量报告", "对账", "商品照片"]
    assert [t["topic"] for t in a["topics"]] == ["buyers", "finance", "pictures"]


def test_random_drops_are_answered_or_asked(shop):  # noqa: F811
    c, rnd = shop.client(), random.Random(3)
    _studio(c)
    market._add(c, words="portable blender")
    pool = [*PAIR, _table("账本.csv", pickup.ledger(20, 1)), _table("应收.csv", pickup.unpaid()),
            _table("回款.csv", pickup.received()), _photo(), ("broken.png", b"\x89PNG"),
            ("t.csv", trends._csv({"portable blender": [50] * 260})),
            ("Products.csv", market._products()), ("notes.csv", b"a,b\n1,2\n"),
            (ideas.NEW, ideas._new(("ice maker", 90, "250%"))), _visits(1000, 40)]
    ends = {"answer": 0, "error": 0}
    for _ in range(25):
        files, answers = rnd.sample(pool, rnd.randint(1, 5)), {}
        for _step in range(8):
            before = len(_runs())
            r = c.post("/api/chat/files", data={
                "files": [(io.BytesIO(raw), name) for name, raw in files],
                "answers": json.dumps(answers)})
            got = r.get_json()
            assert r.status_code in (200, 400), got
            if "ask" not in got:
                break
            assert len(_runs()) == before and got["ask"]["key"] not in answers
            answers[got["ask"]["key"]] = rnd.choice(got["ask"]["options"])["value"]
        assert "ask" not in got
        ends["answer" if r.status_code == 200 else "error"] += 1
        if r.status_code == 200:
            a = _answer(got)
            told = {n for x in a["read"] for n in x["names"]} | {o["name"] for o in a["others"]}
            assert told == {name for name, _raw in files}
    assert min(ends.values()) > 2


# ---------------------------------------------------------------------------
# A typed question
# ---------------------------------------------------------------------------
def test_a_typed_wish_leads_to_the_button_and_starts_nothing(client, use):
    fake = use({"do": "look", "topic": "titles", "about": "瑜伽垫"},
               {"do": "answer", "text": "{N1}还没写，点下面的按钮就能开始。", "show": ["N1"]})
    turn = _last(_ask(client, "帮我给瑜伽垫写个标题"))
    (item,) = turn["answer"]["topics"][0]["items"]
    assert item["work"]["kind"] == "listing" and not turn["answer"]["note"]
    assert len(fake.asked) == 2
    with db.session_scope() as s:
        assert s.query(AcqDraft).filter(AcqDraft.kind != "chat").count() == 0
    use({"do": "look", "topic": "titles"},
        *[{"do": "answer", "text": "我已经帮你写好了标题。", "show": []}] * 2)
    answer = _last(_ask(client, "写标题"))["answer"]
    assert answer["said"] is None and answer["note"] == chat_agent.DROPPED


def test_a_wrong_word_about_an_idea_is_refused(new):
    market._add(new, price="")                          # a figure is missing: 还不知道
    seen = chat_agent.Seen()
    with db.session_scope() as s:
        company = s.query(DiscCandidate).one().company_id
    seen.add(chat_facts.look(company, "ideas"))
    rules = chat_facts.pack()
    assert chat_agent.problems("{N1}可以试卖。", seen, rules)
    assert not chat_agent.problems("{N1}还不知道能不能卖。", seen, rules)


# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------
def _pdf(client, page, turn=None, status=200):
    turn = page["turns"][-1]["id"] if turn is None else turn
    r = client.get(f"/api/chat/{page['id']}/pdf?turn={turn}")
    assert r.status_code == status, r.data[:200]
    return r


def test_an_answer_becomes_a_pdf(client, monkeypatch, tmp_path):
    seen = {}
    real = chat_tests.chat.pdf_report.build_report_pdf
    monkeypatch.setattr(chat_tests.chat.pdf_report, "build_report_pdf",
                        lambda **kw: seen.update(kw) or real(**kw))
    page = _ready(client, "ads")
    r = _pdf(client, page)
    assert r.data.startswith(b"%PDF-") and r.mimetype == "application/pdf"
    assert "attachment" in r.headers["Content-Disposition"]
    report = page["turns"][0]["answer"]["topics"][0]
    text = seen["markdown_text"]
    assert report["headline"] in text and seen["report_title"] == page["turns"][0]["question"]
    for item in report["items"]:
        assert f"### {item['name']}：{item['verdict']}" in text
        assert all(f"- {f['label']}：{f['value']}" in text for f in item["figures"])
    assert not os.path.exists(seen["out_path"])         # no copy is kept
    client.post("/api/acquisition/actions", json={"keys": [report["items"][0]["key"]],
                                                  "decision": "done"})
    _pdf(client, page)
    assert "你的回答：" in seen["markdown_text"]


def test_a_pdf_about_files_names_those_that_were_not_read(shop, monkeypatch):  # noqa: F811
    seen = {}
    monkeypatch.setattr(chat_tests.chat.pdf_report, "build_report_pdf", lambda **kw: seen.update(kw))
    page = _drop(shop.client(), *PAIR, _table("应收.csv", pickup.unpaid()))
    _pdf(shop.client(), page)
    text = seen["markdown_text"]
    assert "- **对账**（平台.csv、银行.csv）：应收 ¥" in text and "- 应收.csv：这是应收发票台账，" in text
    assert "## 和上传前比" not in text                  # the first files: nothing to compare with


def test_a_pdf_is_only_for_its_account_and_for_a_report(client, use):
    page = _ready(client, "ads")
    _pdf(client, page, turn=page["turns"][0]["id"] + 99, status=404)
    _pdf(client, page, turn="x", status=404)
    use({"do": "cannot"})
    _pdf(client, _ask(client, "明天下雨吗"), status=404)
    stranger = app.app.test_client()
    assert stranger.get(f"/api/chat/{page['id']}/pdf?turn=1").status_code == 401
    r = stranger.post("/api/signup", json={"email": "b@example.com", "password": "password123"})
    if r.status_code == 200:
        _pdf(stranger, page, status=404)
