"""
test_agent_store.py — what the agent keeps, and who may go on with it: questions that wait for
hours, a restart, two processes, stop, pause, taking over, 手动, taking back, encryption, no key.

Prepared answers stand in the place of the model (agent_plays.py), so nothing is asked or paid.
"""
import json

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import text

from agent_team import (acq_costs, acq_listing, agent, agent_store, agent_tools, config, db, delivery,
                        metrics_store, model_keys, models as m, providers)
from agent_team.acq_costs import ProductError
from tests import agent_goals as goals, agent_shops as shops
from tests.test_agent import SEND, TO_SEA, built, shop, waiting, yes  # noqa: F401 — fixtures

LOOK = [[("look", {"topic": "costs"})], "看过了。"]
TWO_LOOKS = [[("look", {"topic": "costs"}), ("look", {"topic": "ads"})], "看过了。"]
NEW_TITLE = "压蒜器 Garlic Press Steel"
CHANGE = [[("change_listing", {"product": "压蒜器", "title": NEW_TITLE})], "已经替换压蒜器存着的文案。"]


def state(s, goal_id):
    return agent.read(s.company, goal_id)


def refused(call, *args, **kwargs):
    with pytest.raises(ProductError) as e:
        call(*args, **kwargs)
    return e.value


def in_the_middle(s, play, act, at=1, goal="看一下"):
    """Work on a goal, and do `act(goal id)` right before the model's answer number `at`, as another
    process would. Returns the goal as it is afterwards."""
    model = s.plays(play)

    def ask(*a, **k):
        if model.n == at:
            act(job["g"].id)
        return model(*a, **k)
    s.patch.setattr(providers, "chat_once", ask)
    job = agent.start(s.company, s.account, goal)
    agent.run(**job)
    return state(s, job["g"].id)


# ---------------------------------------------------------------------------
# A question that waits
# ---------------------------------------------------------------------------
def test_a_question_survives_a_restart_and_is_answered_by_another_process(shop):  # noqa: F811
    s = shop()
    s.plays(SEND)
    now = waiting(s, TO_SEA)
    db.init_db(str(s.folder / "brain.db"))          # a new process: nothing in memory
    assert agent_store.cut_off_everywhere() == 0
    again = state(s, now["id"])
    assert again["state"] == "waiting" and again["ask"] == now["ask"]
    assert yes(s, again)["state"] == "done" and len(s.outbox) == 1


def test_two_processes_answer_at_once_and_one_wins(shop):  # noqa: F811
    s = shop()
    s.plays(SEND)
    now = waiting(s, TO_SEA)
    args = (s.company, now["id"], now["ask"]["id"], now["ask"]["mark"])
    job = agent.answer(*args, yes=True)
    assert refused(agent.answer, *args, yes=False).status == 409       # the other click
    agent.run(**job)
    assert len(s.outbox) == 1


def test_an_answer_needs_the_question_that_is_on_the_screen(shop):  # noqa: F811
    s = shop()
    s.plays(SEND)
    now = waiting(s, TO_SEA)
    ask = now["ask"]
    for ask_id, sign in (("other", ask["mark"]), (ask["id"], "other"), (None, None)):
        assert refused(agent.answer, s.company, now["id"], ask_id, sign, yes=True).status == 409
    for odd in (None, "yes", 1):
        refused(agent.answer, s.company, now["id"], ask["id"], ask["mark"], yes=odd)
    assert state(s, now["id"])["state"] == "waiting" and not s.outbox


def test_a_goal_that_waits_leaves_room_for_another(shop):  # noqa: F811
    s = shop()
    s.plays(SEND)
    first = waiting(s, TO_SEA)
    s.plays(LOOK)
    assert waiting(s, "看一下成本")["state"] == "done"
    assert state(s, first["id"])["state"] == "waiting"


def test_only_one_goal_is_worked_on_at_a_time(shop):  # noqa: F811
    s = shop()
    s.plays(LOOK)
    job = agent.start(s.company, s.account, "看一下成本")
    assert refused(agent.start, s.company, s.account, "看一下广告").status == 409
    agent.run(**job)
    assert waiting(s, "看一下广告")["state"] == "done"


# ---------------------------------------------------------------------------
# A restart
# ---------------------------------------------------------------------------
class Cut(BaseException):
    """The process ends here."""


def cut_at(s, play, method, goal):
    """A goal whose process dies inside `method` of agent_tools.Tools."""
    def dies(*_a, **_k):
        raise Cut()
    s.plays(play)
    job = agent.start(s.company, s.account, goal)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(agent_tools.Tools, method, dies)
        with pytest.raises(Cut):
            agent.run(**job)
    return job["g"].id


def test_a_restart_pauses_the_goal_and_it_can_go_on(shop):  # noqa: F811
    s = shop()
    goal = cut_at(s, LOOK, "look", "看一下成本")
    now = state(s, goal)
    assert (now["state"], now["why"]) == ("paused", "restart")
    agent.run(**agent.go_on(s.company, goal))
    now = state(s, goal)
    assert now["state"] == "done" and [x["tool"] for x in now["steps"] if x["ok"]] == ["look"]


def test_a_step_that_was_cut_off_is_not_simply_done_again(shop):  # noqa: F811
    """It may have sent the letter before the process died: the agent must look first."""
    s = shop()
    s.plays(SEND)
    now = waiting(s, TO_SEA)
    job = agent.answer(s.company, now["id"], now["ask"]["id"], now["ask"]["mark"], yes=True)
    with pytest.MonkeyPatch.context() as patch:
        def dies(*_a, **_k):
            raise Cut()
        patch.setattr(agent_tools, "post_reminder", dies)
        with pytest.raises(Cut):
            agent.run(**job)
    assert state(s, now["id"])["state"] == "paused"
    agent.run(**agent.go_on(s.company, now["id"]))
    row = agent_store.load(s.company, now["id"])
    assert not s.outbox
    assert agent.HALFWAY in [x.get("content") for x in row.memory["messages"]]
    assert any(x["ok"] is None and "不知道" in x["text"] for x in row.record["steps"] if x["kind"] == "do")


def test_a_goal_that_is_worked_on_elsewhere_is_left_alone(shop):  # noqa: F811
    """The lock of a living process says that it is not cut off."""
    s = shop()
    seen = []
    now = in_the_middle(s, LOOK, lambda g: seen.append(agent_store.cut_off_everywhere()))
    assert seen == [0] and now["state"] == "done"


# ---------------------------------------------------------------------------
# Stop, pause, taking over
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("at", [0, 1])
def test_after_a_stop_no_further_step_follows(shop, at):  # noqa: F811
    s = shop()
    now = in_the_middle(s, [*[[("look", {"topic": t})] for t in ("costs", "ads", "buyers")], "看过了。"],
                        lambda g: agent.stop(s.company, g), at=at)
    assert now["state"] == "stopped" and s.model.n == at + 1
    assert len([x for x in now["steps"] if x["kind"] == "do"]) == at
    assert now["report"]["text"].startswith(agent.HALTED)
    assert refused(agent.stop, s.company, now["id"]).status == 409
    assert refused(agent.go_on, s.company, now["id"]).status == 409


def test_a_stop_between_two_tools_of_one_answer(shop):  # noqa: F811
    s, look = shop(), agent_tools.Tools.look

    def stops(tools, **args):
        agent.stop(s.company, agent_store.newest(s.company, 1)[0].id)
        return look(tools, **args)
    s.patch.setattr(agent_tools.Tools, "look", stops)
    s.plays(TWO_LOOKS)
    now = waiting(s, "看一下")
    steps = [x for x in now["steps"] if x["kind"] == "do"]
    assert now["state"] == "stopped" and len(steps) == 1
    assert steps[0]["ok"] and "成本" in steps[0]["text"]        # what ran is still written down


def test_a_goal_that_waits_can_be_stopped(shop):  # noqa: F811
    s = shop()
    s.plays(SEND)
    now = waiting(s, TO_SEA)
    agent.stop(s.company, now["id"])
    assert refused(agent.answer, s.company, now["id"], now["ask"]["id"], now["ask"]["mark"], yes=True)
    assert state(s, now["id"])["ask"] is None and not s.outbox


def test_taking_over_pauses_it_and_it_looks_again_before_it_goes_on(shop):  # noqa: F811
    s, mine = shop(), f"listing:{shops.PRESS}"
    play = [[("listing", {"product": "压蒜器"})], [("look", {"topic": "ads"})], "看过了。"]

    def touches(goal):
        assert mine in agent.read(s.company, goal)["things"]        # what the page compares with
        agent.pause(s.company, goal, [mine])
    now = in_the_middle(s, play, touches)
    assert (now["state"], now["why"], now["touched"]) == ("paused", "taken", [mine])
    agent.run(**agent.go_on(s.company, now["id"]))
    row = agent_store.load(s.company, now["id"])
    assert row.state == "done"
    assert agent.TAKEN_NOTE in [x["content"] for x in row.memory["messages"]]


def test_a_letter_changed_by_the_seller_before_the_yes_is_shown_again(shop):  # noqa: F811
    s = shop()
    s.plays(SEND)
    now = waiting(s, TO_SEA)
    letter = metrics_store.list_dunning_messages(s.company)[0]
    metrics_store.save_dunning_edit(s.company, letter["id"], "我自己写的信")
    now = yes(s, now)
    assert now["ask"]["changed"] and "我自己写的信" in now["ask"]["question"]


# ---------------------------------------------------------------------------
# 代理 / 手动, and no key
# ---------------------------------------------------------------------------
def test_in_manual_the_agent_does_nothing(shop):  # noqa: F811
    s = shop()
    s.plays(SEND)
    now = waiting(s, TO_SEA)
    agent.switch(s.company, mode="manual")
    asked = s.model.n
    assert "手动" in str(refused(agent.start, s.company, s.account, "看一下成本"))
    assert "手动" in str(refused(agent.answer, s.company, now["id"], now["ask"]["id"],
                               now["ask"]["mark"], yes=True))
    assert s.model.n == asked and not s.outbox and agent.home(s.company)["mode"] == "manual"
    agent.switch(s.company, mode="agent")
    assert yes(s, now)["state"] == "done"


def test_switching_to_manual_pauses_what_is_being_done(shop):  # noqa: F811
    s = shop()
    now = in_the_middle(s, LOOK, lambda g: agent.switch(s.company, mode="manual"))
    assert (now["state"], now["why"]) == ("paused", "manual")
    assert refused(agent.go_on, s.company, now["id"])
    agent.switch(s.company, mode="agent")
    agent.run(**agent.go_on(s.company, now["id"]))
    assert state(s, now["id"])["state"] == "done"


def test_without_a_key_it_says_so_and_the_rest_works(shop):  # noqa: F811
    s = shop()
    s.plays(LOOK)
    model_keys.delete(s.company, "qwen")
    for name, p in config.PROVIDERS.items():            # the site has keys, and none of them may pay
        if name != "ollama":
            s.patch.setenv(p["env_key"], "sk-of-the-site-00000001")
    home = agent.home(s.company)
    assert not home["ready"] and "设置" in home["reason"]
    assert "密钥" in str(refused(agent.start, s.company, s.account, "看一下成本"))
    assert s.model.n == 0 and not home["goals"]
    acq_costs.save_product(s.company, {"platform": "amazon", "currency": "USD", "product_id": "B0HANDMADE",
                                       "name": "手动加的"})
    assert any(p["name"] == "手动加的" for p in acq_costs.list_products(s.company))


def test_the_keys_of_the_site_never_pay(shop):  # noqa: F811
    s = shop()
    s.patch.setenv("DASHSCOPE_API_KEY", "sk-of-the-site-00000001")
    s.play(goals.BY_KEY["owed"])
    assert {tuple(a["payer"].keys) for a in s.model.asked} == {("qwen",)}
    assert "sk-of-the-site" not in str([a["payer"].keys for a in s.model.asked])


def test_a_refused_key_pauses_with_the_reason(shop):  # noqa: F811
    s = shop()
    s.patch.setattr(providers, "chat_once", lambda *a, **k: (_ for _ in ()).throw(
        providers.NoAnswer("Error 401 invalid_api_key", 401)))
    now = waiting(s, "看一下成本")
    assert (now["state"], now["why"]) == ("paused", "key") and "密钥" in now["why_text"]
    s.plays(LOOK)
    agent.run(**agent.go_on(s.company, now["id"]))
    assert state(s, now["id"])["state"] == "done"


def test_a_blocked_account_stops_working(shop):  # noqa: F811
    s = shop()

    def block(_goal):
        with db.session_scope() as session:
            session.query(m.Account).one().status = m.ACCOUNT_SUSPENDED
    now = in_the_middle(s, [[("look", {"topic": "costs"})], [("look", {"topic": "ads"})], "看过了。"], block)
    assert (now["state"], now["why"]) == ("paused", "blocked") and s.model.n == 2


# ---------------------------------------------------------------------------
# The limit of a day
# ---------------------------------------------------------------------------
def test_the_limit_of_a_day_is_asked_about_and_kept(shop):  # noqa: F811
    s = shop()
    goals.spend(s.company, 0.97)
    s.plays(GOING_ON := [[("write_listing", {"product": "压蒜器"})], "没有写。"])
    now = waiting(s, "给压蒜器写新文案")
    assert now["state"] == "waiting" and now["ask"]["kind"] == "limit"
    assert "US$1.00" in now["ask"]["question"] and "US$0.50" in now["ask"]["question"]
    now = yes(s, now, said=False)
    assert now["state"] == "done" and agent_store.spent(s.company) <= 1_000_000
    # A yes is for that goal only.
    s.plays(GOING_ON)
    now = yes(s, waiting(s, "给压蒜器写新文案"))
    assert now["state"] == "done" and acq_listing.payload(s.company, shops.PRESS)["draft"]
    assert waiting(s, "看一下成本")["ask"]["kind"] == "limit"


def test_the_seller_can_change_the_limit(shop):  # noqa: F811
    s = shop()
    assert agent.home(s.company)["limit"] == 1.0
    assert agent.switch(s.company, limit=3.5)["limit"] == 3.5
    for odd in (-1, 1000, "viel", None, True):
        if odd is not None:
            refused(agent.switch, s.company, limit=odd)
    assert agent.home(s.company)["limit"] == 3.5
    agent.switch(s.company, limit=0)
    s.plays(LOOK)
    assert waiting(s, "看一下成本")["ask"]["kind"] == "limit" and s.model.n == 0


# ---------------------------------------------------------------------------
# Taking back
# ---------------------------------------------------------------------------
def test_a_replaced_text_can_be_taken_back(shop):  # noqa: F811
    s = shop()
    old = acq_listing.payload(s.company, shops.PRESS)["inputs"]
    s.plays(CHANGE)
    now = yes(s, waiting(s, f"把压蒜器的标题换成 {NEW_TITLE}"))
    new = acq_listing.payload(s.company, shops.PRESS)["inputs"]
    assert new["title"] == NEW_TITLE and new["bullets"] == old["bullets"]
    step = next(x for x in now["steps"] if x["undo"])
    agent.undo(s.company, now["id"], step["n"])
    assert acq_listing.payload(s.company, shops.PRESS)["inputs"] == old
    assert refused(agent.undo, s.company, now["id"], step["n"]).status == 409
    assert next(x for x in state(s, now["id"])["steps"] if x["n"] == step["n"])["undone"]


def test_what_the_seller_changed_since_is_not_taken_back(shop):  # noqa: F811
    s = shop()
    s.plays(CHANGE)
    now = yes(s, waiting(s, f"把压蒜器的标题换成 {NEW_TITLE}"))
    inputs = agent_tools._typed(acq_listing.payload(s.company, shops.PRESS)["inputs"])
    acq_listing.save(s.company, shops.PRESS, {**inputs, "title": "Mine"})
    step = next(x for x in now["steps"] if x["undo"])
    assert refused(agent.undo, s.company, now["id"], step["n"]).status == 409
    assert acq_listing.payload(s.company, shops.PRESS)["inputs"]["title"] == "Mine"


def test_a_mark_a_letter_and_an_invitation_can_be_taken_back(shop):  # noqa: F811
    s = shop()
    for key in ("mark_done", "owed", "invite"):
        r = s.play(goals.BY_KEY[key])
        steps = [x for x in r.now["steps"] if x["undo"]]
        assert steps, key
        for step in steps:
            agent.undo(s.company, r.now["id"], step["n"])
    assert not agent_tools._action_ids(s.company)
    assert {x["state"] for x in metrics_store.list_dunning_messages(s.company)} == {"dismissed"}
    assert not [x for x in goals.world(s.company) if x[0] == "creator" and x[1] == "homecook_lily"]


def test_sending_and_deleting_offer_no_way_back(shop):  # noqa: F811
    s = shop()
    r = s.play(goals.BY_KEY["send_yes"])
    assert not [x for x in r.now["steps"] if x["undo"] and x["tool"] == "send_reminder"]
    s = shop(shops.build_second)
    r = s.play(goals.BY_KEY["delete_yes"])
    assert not [x for x in r.now["steps"] if x["undo"]]


# ---------------------------------------------------------------------------
# What is stored
# ---------------------------------------------------------------------------
def test_nothing_readable_is_stored_when_the_site_has_keys(shop):  # noqa: F811
    s = shop()
    s.patch.setenv("FERNET_KEYS", Fernet.generate_key().decode())
    model_keys._store("seller@example.com", "qwen", "cn", "sk-made-up-for-the-agent-0002", True)
    s.plays([[("who_owes", {})], "海蓝贸易欠 ¥12,000.00。"])
    now = waiting(s, "谁欠我钱 purple-elephant")
    assert now["state"] == "done" and "12,000" in now["report"]["text"] and "purple" in now["goal"]
    with db.session_scope() as session:
        raw = json.dumps([list(map(str, row)) for row in session.execute(
            text("select goal, record, memory from agent_goals"))], ensure_ascii=False)
    assert "purple" not in raw and "海蓝" not in raw and "look" not in raw
    s.patch.setenv("FERNET_KEYS", Fernet.generate_key().decode())       # the keys were changed
    lost = state(s, now["id"])
    assert not lost["readable"] and agent.home(s.company)["goals"]


def test_a_follow_up_knows_the_goal_before(shop):  # noqa: F811
    s = shop()
    s.plays([[("write_reminder", {"customer": "海蓝贸易"})], "给海蓝贸易的催款消息写好了，是草稿，没有发送。"])
    waiting(s, TO_SEA.replace("发到", "先不发，邮箱是"))
    s.plays([[("send_reminder", {"customer": "海蓝贸易", "to": goals.SEA_MAIL})], "已经发送给海蓝贸易。"])
    now = yes(s, waiting(s, "发出去吧"))
    assert now["state"] == "done" and len(s.outbox) == 1 and not now["report"]["dropped"]


def test_words_for_stop_yes_and_no(shop):  # noqa: F811
    """One line typed or spoken does the same as the buttons: that is what the voice will use."""
    s = shop()
    s.plays(SEND)
    now = waiting(s, TO_SEA)
    say = lambda line, ask=None: agent.say(s.company, s.account, line, *(
        (ask["id"], ask["mark"]) if ask else ()))
    assert "没有要你回答" in str(refused(say, "好的"))             # a yes without its question is nothing
    g, job = say("不要。", now["ask"])
    agent.run(**job)
    assert state(s, g.id)["state"] == "done" and not s.outbox
    s.plays(SEND)
    now = waiting(s, TO_SEA)
    g, job = say("停！")
    assert job is None and g.id == now["id"] and state(s, g.id)["state"] == "stopped"
    assert "没有在做" in str(refused(say, "停"))


def test_a_goal_can_be_deleted_unless_it_is_worked_on(shop):  # noqa: F811
    s, seen = shop(), []
    now = in_the_middle(s, LOOK, lambda g: seen.append(refused(agent_store.delete, s.company, g).status))
    assert seen == [409] and now["state"] == "done"
    agent_store.delete(s.company, now["id"])
    assert refused(agent.read, s.company, now["id"]).status == 404
    s.plays(SEND)
    now = waiting(s, TO_SEA)
    agent_store.delete(s.company, now["id"])        # and its question is gone
    assert refused(agent.answer, s.company, now["id"], now["ask"]["id"], now["ask"]["mark"], yes=True)
    assert not s.outbox


def test_goals_end_when_nothing_new_is_found(shop):  # noqa: F811
    """The blender of the second paid run used fourteen steps and found nothing after the first. Now
    it ends after four. The recorded report names cash figures of a later step, which nobody looked up
    this time, so it is refused; a model would write from what it has."""
    s = shop()
    now = s.play(goals.BY_KEY["idea"], "idea", "second")
    assert sum(x["kind"] == "do" for x in now.steps) == 4
    assert any("没有查到新的东西" in x["text"] for x in now.steps if x["kind"] == "note")
    assert now.dropped and "¥" not in now.text and "US$6.00" in now.text


def test_a_server_of_others_lets_the_seller_send_it_himself(shop):  # noqa: F811
    """The rule of 应收账款 (own_mailbox) holds for the agent too."""
    s = shop()
    s.patch.setattr(agent_tools.site_owner, "is_owner", lambda _c: False)
    s.patch.setenv("OWN_MAILBOX_FOR_REMINDERS", "1")
    assert not any(x["function"]["name"] == "send_reminder" for x in agent_tools.schemas(s.company))
    s.plays(SEND)
    now = waiting(s, TO_SEA)                    # a model that calls it all the same
    assert now["state"] == "done" and not s.outbox
    assert any("应收账款" in x["text"] for x in now["steps"] if x["tool"] == "send_reminder")


def test_a_mail_that_may_or_may_not_have_left_is_not_sent_again(shop):  # noqa: F811
    s = shop()
    s.plays([*SEND[:2], SEND[1], "不知道有没有发出去，请你看一下。"])
    tries = []

    def unsure(to, *_a, **_k):
        tries.append(to)
        return False, delivery.DeliveryUncertain("lost")
    s.patch.setattr(delivery, "send_email", unsure)
    now = yes(s, waiting(s, TO_SEA))
    assert len(tries) == 1 and now["state"] == "done"
    assert metrics_store.list_dunning_messages(s.company)[0]["state"] == "unknown"
