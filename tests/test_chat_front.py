"""
test_chat_front.py — 聊天 (/chat) as the first page: no menu, and everything reachable from it.

  - Every page of the app is in 全部页面, opens at its address, and is known to the router.
  - A page the app's own sentences name in 「」 is one the chat page can link to.
  - The summary says what waits for the seller on 今日 and in the watched folder, without a file
    name in it: the summary can go to a model.
  - A summary that fails, or a chat that cannot be read any more, does not take the page down.
  - 设置 holds the keys, the costs, the folder and the morning email; the old address still works.

Network-free, no real model. Run from the project root:

    .venv/bin/python -m pytest tests/test_chat_front.py -v
"""
import json
import os
import re
import sys
from datetime import datetime, time, timedelta, timezone

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import (acq_costs, acq_writer, chat, chat_facts, config, db,  # noqa: E402
                        file_pickup, operator_items)
from agent_team.models import RUN_FAILED, RUN_SUCCEEDED, AcqDraft  # noqa: E402
from tests import test_file_pickup as pickup  # noqa: E402
from tests import test_operator_items as items  # noqa: E402
from tests.test_chat import _ask, _last, _read, _ready, _say, client, key, new, use  # noqa: E402, F401
from tests.test_chat import LOOK  # noqa: E402
from tests.test_file_pickup import shop  # noqa: E402, F401

RULES = chat_facts.pack()
PAGES = [href for href, _label, _what in RULES["pages"]]


@pytest.fixture(autouse=True)
def no_model(monkeypatch):
    monkeypatch.setattr(acq_writer, "router", lambda listener: pytest.fail("no model here"))


def _source(*path):
    with open(os.path.join(ROOT, "frontend", *path), encoding="utf-8") as fh:
        return fh.read()


def _home(client):
    r = client.get("/api/chat")
    assert r.status_code == 200, r.get_json()
    return r.get_json()


def _notes(client):
    (report,) = _home(client)["opening"]["topics"]
    return " ".join(report["notes"])


def _routes():
    """The addresses the page's router knows, as Python expressions."""
    found = re.findall(r"\{ pattern: /(.+?)/, view:", _source("js", "main.js"))
    assert len(found) > 20
    return [re.compile(p.replace(r"\/", "/")) for p in found]


# ---- every page is reachable ---------------------------------------------------------------
def test_every_page_of_the_old_menu_is_listed_and_opens(new):
    """The menu had 今日, 工作流 (three pages), 获客, 商品素材 and 模型密钥; Fusion has its own link."""
    for path in ("/today", "/agents", "/cross-border", "/markets", "/acquisition", "/studio/listing",
                 "/studio/pictures", "/settings"):
        assert path in PAGES
    assert '<a href="/fusion" data-nav>' in _source("js", "views", "chat.js")
    names = _home(new)["names"]
    routes, nobody = _routes(), app.app.test_client()
    for path in {*PAGES, *names.values(), *(t["link"][0] for t in RULES["topics"].values()),
                 *(p[0] for p in RULES["places"].values())}:
        assert new.get(path).status_code == 200, path
        assert any(r.search(path) for r in routes), path
        assert path == "/agents" or nobody.get(path).status_code == 302, path
    assert len(set(PAGES)) == len(PAGES)


def test_old_addresses_still_open(new):
    for path in ("/model-keys", "/workflow", "/new", "/reports", "/schedule", "/brain", "/recon",
                 "/ar", "/acquisition/amazon", "/studio", "/fusion", "/company-brain"):
        assert new.get(path).status_code == 200, path


def test_a_page_named_in_a_sentence_of_the_app_has_a_link(new):
    """There is no menu to look the name up in."""
    names = _home(new)["names"]
    named = re.compile(r"(?:到|在|去)「([^」{]+)」")
    for module in ("chat", "chat_facts", "chat_files", "chat_work"):
        with open(os.path.join(ROOT, "agent_team", f"{module}.py"), encoding="utf-8") as fh:
            for name in named.findall(fh.read()):
                assert name in names or name == "全部页面", (module, name)
    for name in re.findall(r"请到「(.+?)」或「(.+?)」撤销", _source("js", "views", "chat.js"))[0]:
        assert name in names


def test_the_list_of_pages_is_needed_at_boot(monkeypatch):
    for missing in ("pages", "names"):
        monkeypatch.setattr(acq_costs, "load_yaml", lambda name, gone=missing: {
            k: v for k, v in RULES.items() if k != gone})
        with pytest.raises(acq_costs.PackError):
            chat_facts.validate_pack()


# ---- the first page ------------------------------------------------------------------------
def test_the_chat_is_home_and_there_is_no_menu():
    main, shell = _source("js", "main.js"), _source("index.html")
    assert 'const HOME = "/chat";' in main and 'path === "/" && state.account' in main
    assert "mainNav" not in main + shell
    landing = _source("js", "views", "landing.js")
    assert landing.count('href="/chat" data-nav>开始使用</a>') == 3


def test_a_new_seller_is_told_how_to_start(new):
    page = _home(new)
    (report,) = page["opening"]["topics"]
    assert report["found"] is False and "拖进来" in report["notes"][0]
    assert "「产品成本表」" in report["notes"][1] and len(report["notes"]) == 2
    assert page["chats"] == [] and len(page["pages"]) == len(PAGES)


def test_the_report_wizard_belongs_to_the_report_page():
    assert "maybeAutoOpenOnboarding" not in _source("js", "main.js")
    assert "maybeAutoOpenOnboarding(" in _source("js", "views", "workflow.js")


def test_a_chat_is_dated_by_the_sellers_day(new):
    """At 00:30 in Shanghai it is still yesterday in UTC, which is how times are stored."""
    page, today = _ready(new, "ads"), operator_items.business_today()
    night = datetime.combine(today, time(0, 30), config.app_timezone())
    with db.session_scope() as s:
        s.query(AcqDraft).one().created_at = night.astimezone(timezone.utc).replace(tzinfo=None)
    assert _home(new)["chats"] == [{"id": page["id"], "title": RULES["topics"]["ads"]["ask"],
                                    "date": today.isoformat()}]


# ---- what 今日 and the folder have to say --------------------------------------------------
def test_problems_that_wait_for_a_word_are_in_the_summary(shop):
    invoices = [(f"I{i}", "C1", 1000 + i, items.day(1)) for i in range(10)]
    items._ingest(shop.cid, "ar", items._ar(invoices, items.day(5)))
    assert "确认" not in _notes(shop.client())
    short = items._run(shop.cid)
    operator_items.ingest_run(shop.cid, short, "ar", items._ar(invoices[:2], items.day(6)))
    assert "有 8 个问题在新文件里没有了，请在「今日」确认" in _notes(shop.client())
    operator_items.confirm_held(shop.cid, short)
    assert "确认" not in _notes(shop.client())


def test_the_folder_speaks_up_only_when_it_needs_the_seller(shop):
    seller = shop.client()
    assert "自动收取文件" not in _notes(seller)                     # on, and nothing wrong
    shop.drop("我的秘密文件.csv", [{"a": "1", "b": "2"}])
    shop.drop("应收明细.csv", pickup.unpaid())
    shop.check()
    said = _notes(seller)
    assert "1 项核对还在等文件" in said and "1 个文件没有使用" in said and "「设置」" in said
    assert "秘密" not in said and "应收明细" not in said            # a name never reaches a model
    file_pickup.save_job(shop.cid, enabled=False)
    assert "自动收取文件" not in _notes(seller)


@pytest.mark.parametrize("seen, says", [
    ({"folder_error": "/secret/path 打不开"}, "文件夹打不开"),
    ({"recent": [{"status": RUN_FAILED}, {"status": RUN_SUCCEEDED}]}, "最近一次核对没有完成"),
    ({"recent": [{"status": RUN_SUCCEEDED}, {"status": RUN_FAILED}]}, ""),
    ({"settling": ["just.csv"]}, "")])
def test_what_the_folder_says(new, monkeypatch, seen, says):
    quiet = {"enabled": True, "folder_error": "", "settling": [], "waiting": [], "problems": [],
             "recent": []}
    monkeypatch.setattr(file_pickup, "payload", lambda company_id: {**quiet, **seen})
    said = _notes(new)
    assert (says in said and "secret" not in said) if says else "自动收取文件" not in said


def test_the_model_may_not_call_it_fine_while_the_folder_waits(client, use, monkeypatch):
    monkeypatch.setattr(chat_facts.operator_today, "build", lambda company_id: {
        "has_data": True, "act_on": [], "everything_else": [], "sources": [],
        "needs_look": {"held": []}})
    monkeypatch.setattr(chat_facts.acq_actions, "overview", lambda company_id: {
        "actions": {"has_data": True, "items": [], "more": 0, "stale": False}})
    fine = _say("今天一切正常。")
    use({**LOOK, "topic": "today"}, fine)
    assert "一切正常" in json.dumps(_last(_ask(client, "今天有事吗"))["answer"]["said"], ensure_ascii=False)
    monkeypatch.setattr(chat_facts, "_folder", lambda company_id: "自动收取文件：1 个文件没有使用。")
    use({**LOOK, "topic": "today"}, fine, fine)
    assert "一切正常" not in json.dumps(_last(_ask(client, "今天有事吗"))["answer"], ensure_ascii=False)


# ---- it stays up ---------------------------------------------------------------------------
def test_a_summary_that_fails_leaves_the_page_and_the_way_to_every_other(client, monkeypatch):
    _ready(client, "ads")

    def broken(company_id):
        raise RuntimeError("a bad row")

    monkeypatch.setattr(chat_facts.operator_today, "build", broken)
    page = _home(client)
    (report,) = page["opening"]["topics"]
    assert "算不出来" in report["headline"] and "全部页面" in report["notes"][0]
    assert "a bad row" not in json.dumps(page) and report["items"] == []
    assert len(page["chats"]) == 1 and len(page["pages"]) == len(PAGES)


def test_a_chat_whose_key_is_gone_can_still_be_deleted(client, use, monkeypatch):
    from cryptography.fernet import Fernet
    monkeypatch.setenv("FERNET_KEYS", Fernet.generate_key().decode())
    use(LOOK, _say("先看{N1}。", "N1"))
    lost = _ask(client, "瑜伽垫的秘密")["id"]
    monkeypatch.setenv("FERNET_KEYS", Fernet.generate_key().decode())
    kept = _ready(client, "costs")["id"]
    page = _home(client)
    assert {c["id"]: c["title"] == chat.UNREADABLE for c in page["chats"]} == {lost: True, kept: False}
    turn = _last(_read(client, lost))
    assert turn["question"] == chat.UNREADABLE and turn["answer"] is None
    assert client.get(f"/api/chat/{lost}/pdf?turn={turn['id']}").status_code == 404
    _ready(client, "costs", lost)                                   # and it can go on
    fake = use(LOOK, _say("先看{N1}。", "N1"))
    _ask(client, "哪些词该停？", lost)
    assert "gAAAA" not in json.dumps(fake.asked, ensure_ascii=False, default=str)
    assert client.delete(f"/api/chat/{lost}").status_code == 200
    assert [c["id"] for c in _home(client)["chats"]] == [kept]


# ---- 设置 ----------------------------------------------------------------------------------
def test_settings_is_one_page_and_today_only_points_to_it(new):
    assert new.get("/settings").status_code == 200
    assert app.app.test_client().get("/settings").status_code == 302
    page, today = _source("js", "views", "settings.js"), _source("js", "views", "today.js")
    for call in ("mountKeys(", "api.getAcquisition", "api.getTodayPickup", "api.getTodayDigest",
                 "api.saveTodayPickup", "api.saveTodayDigest", "api.checkTodayPickup"):
        assert call in page and call not in today
    assert 'href="/settings"' in today
    assert 'href="/settings" data-nav>设置</a>' in _source("js", "views", "auth.js")
