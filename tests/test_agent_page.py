"""
test_agent_page.py — the agent in the web app: its routes, and what its pages promise.

  - A goal typed on the page is worked on in a thread and can be read until its report is there; the
    answer to a question carries the sign of the text the seller read.
  - Without a key and in 手动 nothing starts, and the chat answers as it always did.
  - The page shows the whole question above its buttons; the bar can stop the agent on every page, and
    each thing the agent can be working on is marked on its own page.

Network-free, no real model. Run from the project root:

    .venv/bin/python -m pytest tests/test_agent_page.py -v
"""
import os
import re
import sys
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from sqlalchemy import select  # noqa: E402

from agent_team import agent_rules, agent_store, agent_tools, db, model_keys, usage  # noqa: E402
from tests.test_agent import MAIL, built, shop  # noqa: E402, F401
from tests.agent_goals import SEA_MAIL  # noqa: E402
from tests.test_agent_store import TO_SEA  # noqa: E402

MARK = "广告词 cheap kitchen gadgets 我已经在 Amazon 停掉了，帮我记成已做。"


def _source(*path):
    with open(os.path.join(ROOT, "frontend", *path), encoding="utf-8") as fh:
        return fh.read()


AGENT, VIEW, CHAT = _source("js", "agent.js"), _source("js", "views", "agent.js"), _source("js", "views", "chat.js")


@pytest.fixture
def web(shop):  # noqa: F811
    """The made-up shop, signed in, and call(path, body) that answers with JSON."""
    s = shop()
    client = app.app.test_client()
    assert client.post("/api/login", json={"email": MAIL, "password": "password1"}).status_code == 200

    def call(path="", body=None, method=None, status=None):
        r = client.open(f"/api/agent{path}", method=method or ("GET" if body is None else "POST"), json=body)
        assert status is None or r.status_code == status, (r.status_code, r.get_json())
        return r.get_json()

    def rest(goal):
        """The goal once its thread has nothing more to do."""
        end = time.monotonic() + 30
        while goal["state"] == "working":
            assert time.monotonic() < end, goal
            time.sleep(0.02)
            goal = call(f"/goals/{goal['id']}")
        return goal
    s.client, s.call, s.rest = client, call, rest
    return s


# ---- the routes ---------------------------------------------------------------------------------
def test_a_goal_from_the_line_to_the_report(web):
    web.plays("selling_less")
    goal = web.call("/goals", {"text": "压蒜器卖得越来越少，帮我处理一下。"}, status=202)
    assert goal["state"] == "working" and goal["goal"].startswith("压蒜器")
    goal = web.rest(goal)
    assert goal["state"] == "done" and "转化率" in goal["report"]["text"] and goal["plan"]
    assert [s["ok"] for s in goal["steps"] if s["kind"] == "do"] == [True] * 3
    home = web.call()
    assert home["goals"][0]["id"] == goal["id"] and home["active"] == [] and 0 < home["spent"] < 0.1
    assert web.client.get(f"/agent/{goal['id']}").status_code == web.client.get("/agent").status_code == 200


def test_a_question_is_answered_with_the_sign_of_its_text(web):
    web.plays("send_yes")
    goal = web.rest(web.call("/goals", {"text": TO_SEA}))
    ask = goal["ask"]
    if ask["kind"] == "text":
        goal = web.rest(web.call(f"/goals/{goal['id']}/answer", {"ask": ask["id"], "mark": ask["mark"], "text": SEA_MAIL}))
        ask = goal["ask"]
    assert ask["kind"] == "yesno" and SEA_MAIL in ask["question"] and "INV-101" in ask["question"]
    url = f"/goals/{goal['id']}/answer"
    for wrong in ({"ask": ask["id"], "mark": "x", "yes": True}, {"ask": "x", "mark": ask["mark"], "yes": True}):
        web.call(url, wrong, status=409)
    web.call(url, {"ask": ask["id"], "mark": ask["mark"], "yes": "yes"}, status=400)
    assert not web.outbox
    done = web.rest(web.call(url, {"ask": ask["id"], "mark": ask["mark"], "yes": True}, status=202))
    assert done["state"] == "done" and [m["to"] for m in web.outbox] == [SEA_MAIL]
    web.call(url, {"ask": ask["id"], "mark": ask["mark"], "yes": True}, status=409)
    assert len(web.outbox) == 1


def test_undo_and_delete(web):
    web.plays("mark_done")
    goal = web.rest(web.call("/goals", {"text": MARK}))
    ask = goal["ask"]
    goal = web.rest(web.call("/goals", {"text": "好的", "ask": ask["id"], "mark": ask["mark"]}))    # as spoken later
    step = next(s for s in goal["steps"] if s["undo"])
    url = f"/goals/{goal['id']}"
    assert web.call(f"{url}/steps/{step['n']}/undo", {}, status=200)["steps"][step["n"] - 1]["undone"]
    web.call(f"{url}/steps/{step['n']}/undo", {}, status=409)
    web.call(url, method="DELETE", status=200)
    web.call(url, status=404)


def test_stop_pause_and_go_on(web):
    web.plays("send_yes")
    goal = web.rest(web.call("/goals", {"text": TO_SEA}))
    assert web.call("/goals", {"text": "停"}, status=200)["state"] == "stopped"
    for what in ("stop", "pause", "go-on"):
        web.call(f"/goals/{goal['id']}/{what}", {}, status=409)
    web.call("/goals", {"text": "停"}, status=400)
    held = agent_store.create(web.company, web.account, "看广告", {"plan": "", "steps": [], "ask": None, "report": None,
                              "why": None, "doing": None}, {"session": {"things": ["listing:B0GARLIC01"]}, "pending": [],
                              "messages": [], "started": None, "yes": None, "turn": 0, "calls": 0, "stale": 0,
                              "found": False, "repairs": 0, "extra": 0, "no_more": False, "closing": None})
    with agent_store.lock(web.company):                         # somebody is working on it
        now = web.call(f"/goals/{held.id}/pause", {"things": ["listing:B0GARLIC01"]}, status=200)
        assert (now["state"], now["why"], now["touched"]) == ("paused", "taken", ["listing:B0GARLIC01"])
    web.plays(["看过了，没有要做的。"])
    assert web.rest(web.call("/goals", {"text": "接着做"}, status=202))["state"] == "done"


def test_the_switch_and_the_limit(web):
    assert web.call()["mode"] == "agent"
    assert web.call("/settings", {"mode": "manual"}, status=200)["mode"] == "manual"
    web.call("/goals", {"text": "压蒜器卖得越来越少"}, status=409)
    home = web.call("/settings", {"limit": 2.5}, status=200)
    assert (home["mode"], home["limit"], home["goals"]) == ("manual", 2.5, [])
    for wrong in ({"mode": "both"}, {"limit": -1}, {"limit": 1000}, {"limit": "x"}):
        web.call("/settings", wrong, status=400)


def test_without_a_key_it_says_so_and_the_rest_is_as_before(web):
    for path in model_keys.files(web.company):
        os.remove(path)
    home = web.call()
    assert not home["ready"] and "密钥" in home["reason"]
    r = web.call("/goals", {"text": "压蒜器卖得越来越少"}, status=400)
    assert r["code"] == "no_models_configured" and "每个页面都可以自己用" in r["error"]
    assert web.client.post("/api/chat/ready", json={"topic": "ads"}).status_code == 200


# ---- what the pages promise ------------------------------------------------------------------------
def test_the_question_stands_above_its_buttons_and_carries_its_sign():
    body = VIEW[VIEW.index("function bodyHTML"):VIEW.index("async function one(")]
    assert body.index('textHTML(rest, " quote")') < body.index('data-do="yes"') < body.index('data-do="no"')
    assert VIEW.count("ask: ask.id, mark: ask.mark") == 2       # yes or no, and a typed answer
    assert 'yes: what === "yes"' in VIEW


def test_every_page_can_stop_it():
    assert 'import "./agent.js"' in _source("js", "main.js")
    for state in ("working", "waiting"):
        line = next(x for x in AGENT.splitlines() if f'g.state === "{state}"' in x and "return say" in x)
        assert 'button("stop"' in line
    assert 'button("stop", "到此为止")' in AGENT


def test_what_it_works_on_is_marked_on_its_page():
    """The names of Session.holds and of data-thing are the same."""
    held = {"listing", "product", "idea"} | set(re.findall(r'\.holds\("(\w+)"', _tools()))
    marked = {"mark"} if "`mark:${d.key}`" in AGENT else set()
    for name in ("acquisition", "acquisition_discover", "acquisition_outreach", "ar", "studio_listing"):
        marked |= set(re.findall(r'(?:data-thing="|dataset\.thing = `)(\w+):\$\{', _source("js", "views", f"{name}.js")))
    assert held == marked == {"listing", "product", "idea", "reminder", "creator", "mark"}


def _tools():
    with open(agent_tools.__file__, encoding="utf-8") as fh:
        return fh.read()


def test_the_page_names_the_same_table_as_the_code():
    words = re.search(r"const TABLE = \[(.*?)\n\];|const TABLE = \[(.*?)\]\];", VIEW, re.S).group(0)
    alone, asks, never = re.findall(r'\["[^"]+", "[^"]*", "([^"]+)"\]', words)
    for word in ("看数据", "计算", "打开页面", "核对", "清单", "文案", "上限"):
        assert word in alone
    for word in ("发送", "删除", "标记成已做", "替换", "超过每天的上限"):
        assert word in asks
    for word in ("密码", "密钥", "账号"):
        assert word in never
    assert {t for t, row in agent_rules.TABLE.items() if row == agent_rules.ASK} == {
        "send_reminder", "delete", "mark", "change_listing", "listing_is_live"}


def test_the_chat_keeps_its_way_in_manual():
    """In 手动 a typed line is a question to the chat, and a page that cannot ask for the agent acts so."""
    assert 'agent && agent.mode === "agent" ? "agent" : "manual"' in CHAT
    assert "api.getAgent().catch(() => null)" in CHAT
    typed = CHAT[CHAT.index("async function ask(question)"):CHAT.index("const load = async")]
    assert typed.index("known.topic") < typed.index("api.sayToAgent") < typed.index("api.askChat")
    assert 'who() === "agent" && agent.ready' in typed


def test_nothing_typed_is_recorded(web):
    """Usage records hold the name of the action and what the calls cost, and no word of the goal."""
    usage.choose(web.company, True, "settings")
    web.plays("selling_less")
    web.rest(web.call("/goals", {"text": "压蒜器卖得越来越少，帮我处理一下。"}))
    with db.session_scope() as session:
        rows = {t: [repr(tuple(r)) for r in session.execute(select(t))] for t in db.Base.metadata.sorted_tables
                if t.name.startswith("usage_")}
    everything = "".join(x for found in rows.values() for x in found)
    assert "agent_goal" in everything and "qwen4-max" in everything
    assert not re.search("压蒜器|GARLIC|帮我", everything)
