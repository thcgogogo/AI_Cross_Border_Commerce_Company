"""
test_own_mailbox.py — where every seller sends payment reminders (催收) from their own mailbox
(config.own_mailbox_for_reminders), the mail address of the site writes only to people who have an
account on it.

  - A seller goes through every route of the app with a stranger's address in every field: the
    stranger never gets anything. The same tour with the rule off does reach the stranger, so it
    would notice. Mail that is sent at a set time is in test_own_mailbox_timed.py.
  - Whatever sends mail is on a list here, with where its address comes from. A new sender fails.
  - The seller marks a reminder as sent. It then holds back the next one like a mail of the app,
    once, and only with the text that the seller saw. A mark set by mistake can be taken back; a
    reminder that the app itself sent never.
  - The owner's account and an install without the rule keep the send button.

Mail goes to a pretend server on this computer. Network-free, no real model. The page is in
test_own_mailbox_page.py. From the project root:

    .venv/bin/python -m pytest tests/test_own_mailbox.py -v
"""
import ast
import glob
import os
import socket
import sys
import threading
from datetime import datetime, timedelta

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import ar_templates, config, db, delivery, dunning, metrics_store as ms  # noqa: E402
from agent_team.models import Delivery, DunningMessage  # noqa: E402
from tests import test_ar_dunning as ar  # noqa: E402
from tests.test_access import (OWNER, SELLER, ask, browser, company_of, owner,  # noqa: E402,F401
                               seller, sign_in)
from tests.test_account_mail import post  # noqa: E402,F401
from tests.test_sellers_pay import wire  # noqa: E402,F401
from tests.test_usage_records import names, sign_up, site  # noqa: E402,F401

STRANGER, OTHER = "customer@stranger.example", "c@example.com"
TEXT = "尊敬的客户：\n\n贵司以下款项已逾期，请安排付款。"
WEBHOOK = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=made-up"


@pytest.fixture(autouse=True)
def rule(monkeypatch):
    monkeypatch.setenv("OWN_MAILBOX_FOR_REMINDERS", "1")


@pytest.fixture
def group(monkeypatch):
    """[(webhook, text)] of what went to a group of 企业微信."""
    sent = []
    monkeypatch.setattr(delivery, "send_wechat_webhook",
                        lambda url, text, **k: sent.append((url, text)) or (True, None))
    return sent


def draft(email=SELLER, customer="C1", tier="reminder", body=TEXT, run_id=None):
    return ms.record_dunning_draft(company_of(email), customer, tier, draft_body=body, amount=500,
                                   run_id=run_id)["id"]


def url(number, act):
    return f"/api/ar/dunning/{number}/{act}"


def mark(client, number, body=TEXT, status=200):
    return ask(client, "POST", url(number, "mark-sent"), {"body": body}, status)


def now(number, email=SELLER):
    return ms.get_dunning_message(company_of(email), number)


def tries():
    with db.session_scope() as s:
        return s.query(Delivery).count()


def reached(post):  # noqa: F811
    return {address for to, _mail in post.mails for address in to}


# ---------------------------------------------------------------------------
# The rule
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("env, setting, holds", [
    ("production", "", True), ("production", "0", False), ("production", "1", True),
    ("", "", False), ("staging", "", False), ("", "1", True), ("", "yes", True)],
    ids=["server", "server_off", "server_on", "own_computer", "staging", "own_computer_on", "word"])
def test_when_it_holds(monkeypatch, env, setting, holds):
    monkeypatch.setenv("APP_ENV", env)
    monkeypatch.setenv("OWN_MAILBOX_FOR_REMINDERS", setting)
    for pays in ("0", "1"):                      # who pays for the AI is another question
        monkeypatch.setenv("SELLERS_PAY_FOR_AI", pays)
        assert config.own_mailbox_for_reminders() is holds


def test_a_seller_is_refused_before_the_draft_is_touched(seller, post):  # noqa: F811
    number = draft()
    before = now(number)
    for body in ({"channel": "email", "to": STRANGER}, {"to": STRANGER}, {"channel": "", "to": STRANGER},
                 {"channel": " email ", "to": STRANGER}, {"channel": "email", "to": SELLER}):
        answer = ask(seller, "POST", url(number, "send"), body, 403)
        assert answer["code"] == "own_mailbox" and "标记为已发送" in answer["error"]
    for channel in ("Email", "EMAIL", "email,wechat", "smtp"):
        ask(seller, "POST", url(number, "send"), {"channel": channel, "to": STRANGER}, 400)
    assert post.mails == [] and tries() == 0
    assert now(number) == before and before["state"] == "draft"


def test_the_page_learns_which_way_holds(owner, seller, monkeypatch):  # noqa: F811
    assert ask(seller, "GET", "/api/ar/dunning")["own_mailbox"] is True
    assert ask(owner, "GET", "/api/ar/dunning")["own_mailbox"] is False
    monkeypatch.setenv("OWN_MAILBOX_FOR_REMINDERS", "0")
    assert ask(seller, "GET", "/api/ar/dunning")["own_mailbox"] is False


def test_the_owner_keeps_the_send_button(owner, seller, post):  # noqa: F811
    number = draft(OWNER)
    answer = ask(owner, "POST", url(number, "send"), {"channel": "email", "to": STRANGER})
    assert answer["message"]["state"] == "sent" and answer["message"]["channel"] == "email"
    assert reached(post) == {STRANGER} and TEXT.split("\n")[0] in post.last(STRANGER)


def test_a_wrong_name_of_the_owner_opens_it_to_nobody(owner, monkeypatch, post):  # noqa: F811
    monkeypatch.setenv("OWNER_EMAIL", "typing-error@example.com")
    ask(owner, "POST", url(draft(OWNER), "send"), {"channel": "email", "to": STRANGER}, 403)
    assert post.mails == []


def test_without_the_rule_everybody_sends_as_before(seller, post, monkeypatch):  # noqa: F811
    monkeypatch.setenv("OWN_MAILBOX_FOR_REMINDERS", "0")
    ask(seller, "POST", url(draft(), "send"), {"channel": "email", "to": STRANGER})
    assert reached(post) == {STRANGER}


def test_the_sellers_own_group_stays_open(seller, group, post):  # noqa: F811
    ms.merge_profile(company_of(SELLER), {"wechat_webhook": WEBHOOK})
    answer = ask(seller, "POST", url(draft(), "send"), {"channel": "wechat"})
    assert answer["message"]["state"] == "sent" and group == [(WEBHOOK, TEXT)] and post.mails == []


# ---------------------------------------------------------------------------
# Every route, every kind of mail, everything that can send one
# ---------------------------------------------------------------------------
WORDS = ("to", "email", "recipient", "recipients", "recipient_email", "address", "addresses", "mail",
         "cc", "bcc", "contact", "contact_email", "delivery_email", "customer", "phone", "name",
         "company", "body", "text", "title", "label", "goal", "message", "about", "value")
LAST = ("/api/logout", "/api/account/")                 # these may end the session


def _addresses(number):
    """Every request the app knows: (method, address). A number is that of the seller's draft."""
    found = []
    for route in app.app.url_map.iter_rules():
        address = route.rule
        for name in route.arguments:
            for kind in ("", "int:", "path:", "string:"):
                address = address.replace(f"<{kind}{name}>", {"kind": "threeflow", "provider": "qwen"}
                                          .get(name, str(number)))
        assert "<" not in address, route.rule
        found += [(m, address) for m in sorted(route.methods - {"HEAD", "OPTIONS"})]
    return sorted(found, key=lambda r: (r[1].startswith(LAST), r))


def _tour(client, number, monkeypatch):
    """Call them all, with the stranger in every field: {address: status}. Nothing leaves this computer."""
    connect = socket.socket.connect

    def here_only(sock, address):
        if isinstance(address, tuple) and address[0] not in ("127.0.0.1", "::1"):
            raise OSError("no network in a test")
        return connect(sock, address)
    monkeypatch.setattr(socket.socket, "connect", here_only)
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, port, *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1" if host == "127.0.0.1" else "192.0.2.1", port))])
    monkeypatch.setitem(app.app.config, "PROPAGATE_EXCEPTIONS", False)     # an error is no mail
    body = {**{word: STRANGER for word in WORDS}, "channel": "email", "channels": ["email"],
            "delivery_channels": ["email"], "id": number, "enabled": True, "on": True,
            "name_cn": STRANGER, "cron_expr": "0 8 * * *", "active": True, "password": "no",
            "profile": {"email": STRANGER}, "prefs": {"delivery_channels": ["email"], "email": STRANGER}}
    answers = {}
    for method, address in _addresses(number):
        with db.session_scope() as s:             # open again, whatever the last request did to it
            s.query(DunningMessage).filter_by(id=number).update(
                {"state": "draft", "sent_at": None, "channel": None, "edited_body": None})
        answer = client.open(address, method=method, json=None if method == "GET" else body)
        answer.get_data()
        answer.close()
        answers[f"{method} {address}"] = answer.status_code
    return answers


def test_no_route_makes_the_site_write_to_a_stranger(seller, post, group, wire, monkeypatch):  # noqa: F811
    answers = _tour(seller, draft(), monkeypatch)
    assert len(answers) > 250 and answers["POST /api/ar/dunning/1/send"] == 403
    # Signed in all the way: only a wrong password is refused.
    assert {a for a, status in answers.items() if status == 401
            and not a.split(" ")[1].startswith(LAST)} == {"POST /api/login"}
    assert reached(post) == {SELLER}              # the test mail of 定时与送达, at least


def test_the_tour_would_notice(seller, post, group, wire, monkeypatch):  # noqa: F811
    monkeypatch.setenv("OWN_MAILBOX_FOR_REMINDERS", "0")
    _tour(seller, draft(), monkeypatch)
    assert reached(post) == {SELLER, STRANGER}


def test_a_visitor_makes_it_write_to_nobody(owner, post, group, wire, monkeypatch):  # noqa: F811
    _tour(browser(), draft(OWNER), monkeypatch)
    assert post.mails == []


# Every function that hands a mail to the mail server, and whose address it goes to.
SENDERS = {
    "app.py: ar_dunning_send": "typed by the seller; refused by _site_mails_customers_of",
    "app.py: delivery_test": "the account's own",
    "agent_team/agent_tools.py: post_reminder": "typed by the seller; refused by agent_tools.mails, the same rule",
    "scripts/agent_paid_run.py: ready": "sends nothing: it puts a counter in the place of send_email",
    "agent_team/account_mail.py: _send": "an account's own; an invitation goes where the owner says",
    "agent_team/delivery.py: _deliver_email": "the account's own, from whoever calls deliver_report",
    "agent_team/delivery.py: deliver_key_notice": "the account's own",
    "agent_team/delivery.py: deliver_digest": "the account's own",
}
# Where the address of a report, a notice or 今日晨报 comes from, as it stands in the source.
OWN_ADDRESS = {"email", "recipient_email", "customer.get('email')",
               "metrics_store.get_company_account_email(company_id)"}


def _sources():
    for path in ["app.py", "scheduler.py", *glob.glob("agent_team/**/*.py", root_dir=ROOT, recursive=True),
                 *glob.glob("scripts/*.py", root_dir=ROOT)]:
        with open(os.path.join(ROOT, path), encoding="utf-8") as f:
            yield path.replace(os.sep, "/"), ast.parse(f.read())


def test_whoever_sends_mail_is_known():
    """A new sender of mail fails here. Before you add it to the list: its address must be that of an
    account, never one that a seller types or uploads (see config.own_mailbox_for_reminders)."""
    senders, transport, addresses = set(), set(), set()
    for path, tree in _sources():
        for top in tree.body:
            for node in ast.walk(top):
                name = getattr(node, "attr", None) or getattr(node, "id", None)
                if name in ("send_email", "_deliver_email"):
                    if path != "agent_team/delivery.py" or name == "send_email":
                        senders.add(f"{path}: {getattr(top, 'name', '?')}")
                if name in ("smtplib", "SMTP", "SMTP_SSL", "send_message", "sendmail"):
                    transport.add(f"{path}: {getattr(top, 'name', '?')}")
                if isinstance(node, ast.keyword) and node.arg == "recipient_email":
                    addresses.add(ast.unparse(node.value))
    assert senders == set(SENDERS)
    assert transport == {"agent_team/delivery.py: send_email"}
    assert addresses <= OWN_ADDRESS, addresses


# ---------------------------------------------------------------------------
# Marked as sent
# ---------------------------------------------------------------------------
def test_a_mark_counts_like_a_mail_of_the_app(seller, post):  # noqa: F811
    number = draft()
    start = datetime.utcnow() - timedelta(seconds=2)
    message = mark(seller, number)["message"]
    assert (message["state"], message["channel"]) == ("sent", "by_hand")
    assert message["sent_at"] and message["approved_at"]
    last = ms.last_dunning(company_of(SELLER), "C1")
    assert last["id"] == number and start <= datetime.fromisoformat(last["sent_at"]) + timedelta(seconds=1)
    assert post.mails == [] and tries() == 0          # nothing left this site
    assert "dunning_send" in names(company_id=company_of(SELLER))


def test_a_new_check_does_not_remind_the_same_customer_again(seller, tmp_path):  # noqa: F811
    cid = company_of(SELLER)

    def check(job):
        ar._run_ar(tmp_path, cid, ms.create_run(cid, "应收", kind="ar"), job)
        return [m for m in ms.list_dunning_messages(cid) if m["customer_key"] == "C1"]
    (first,) = check("one")
    mark(seller, first["id"], first["body"])
    (kept,) = check("two")
    assert kept["state"] == "sent" and kept["id"] == first["id"]
    # Taken back, the customer is free again, and the new check renews the same draft.
    ask(seller, "POST", url(first["id"], "undo-sent"))
    (again,) = check("three")
    assert again["id"] == first["id"] and again["state"] == "draft" and not again["sent_at"]


def test_two_clicks_and_two_tabs_mark_once(seller):  # noqa: F811
    number = draft()
    first = mark(seller, number)["message"]
    assert "已发送" in mark(sign_in(SELLER), number, status=409)["error"]
    assert now(number) == first

    number, answers, start = draft(customer="C2"), [], threading.Barrier(6)

    def click(client):
        start.wait()
        answers.append(client.post(url(number, "mark-sent"), json={"body": TEXT}))
    clicks = [threading.Thread(target=click, args=(sign_in(SELLER),)) for _ in range(6)]
    for t in clicks:
        t.start()
    for t in clicks:
        t.join()
    assert sorted(a.status_code for a in answers) == [200] + [409] * 5
    assert all("已发送" in a.get_json()["error"] for a in answers if a.status_code == 409)


def test_only_the_text_that_the_seller_saw(seller):  # noqa: F811
    number = draft()
    new = "改过的文字：请付款 & 100% + “谢谢”\n第二行 😀"
    ask(seller, "POST", url(number, "edit"), {"body": new})      # in the other tab
    for shown in (TEXT, "", None, 5, ["x"], new + " "):
        answer = mark(seller, number, shown, 409)
        assert answer["code"] == "text_changed" and not now(number)["sent_at"]
    ask(seller, "POST", url(number, "mark-sent"), None, 409)
    message = mark(seller, number, new)["message"]
    assert message["body"] == new and message["state"] == "sent"
    ask(seller, "POST", url(number, "edit"), {"body": "x"}, 404)     # the record stays as it was sent
    assert now(number)["body"] == new


def test_what_cannot_be_marked(seller, post):  # noqa: F811
    cid = company_of(SELLER)
    gone, legal, none = draft(customer="C2"), draft(customer="C3", tier="handoff"), 987654
    ask(seller, "POST", url(gone, "dismiss"))
    ms.claim_dunning_for_send(cid, going := draft(customer="C4"), "email")
    lost = draft(customer="C5")
    ms.mark_dunning_unknown(cid, lost, ms.claim_dunning_for_send(cid, lost, "email")["claimed_at"])
    for number, status in ((gone, 409), (legal, 400), (going, 409), (lost, 409), (none, 404)):
        before = now(number)
        mark(seller, number, status=status)
        assert now(number) == before
    assert ms.mark_dunning_sent(cid, legal, TEXT) is None


def test_nobody_else_can_mark_or_take_back(owner, seller, post):  # noqa: F811
    number = draft()
    for act in ("mark-sent", "undo-sent"):
        assert browser().post(url(number, act), json={"body": TEXT}).status_code == 401
    mark(owner, number, status=404)
    assert now(number)["state"] == "draft"
    mark(seller, number)
    ask(owner, "POST", url(number, "undo-sent"), status=409)
    assert now(number)["state"] == "sent"


# ---------------------------------------------------------------------------
# Taken back
# ---------------------------------------------------------------------------
def test_a_mistake_is_taken_back_and_locks_nobody(seller):  # noqa: F811
    cid, pack = company_of(SELLER), ar_templates.load_pack("通用")
    wanted = dunning.assign_tier(3, 500, None, "确定", pack)

    def outcome():
        return dunning.classify_outcome(wanted, ms.last_dunning(cid, "C1"), pack,
                                        now=datetime.utcnow())["outcome"]
    number = draft()
    mark(seller, number)
    assert outcome() == dunning.OUTCOME_LOCKED
    back = ask(seller, "POST", url(number, "undo-sent"))["message"]
    assert (back["state"], back["sent_at"], back["approved_at"], back["channel"]) == ("draft", None, None, "")
    assert outcome() == dunning.OUTCOME_NEW
    ask(seller, "POST", url(number, "undo-sent"), status=409)        # a second click
    ask(seller, "POST", url(number, "edit"), {"body": "新的文字"})
    mark(seller, number, "新的文字")
    back = ask(seller, "POST", url(number, "undo-sent"))["message"]
    assert back["state"] == "edited" and back["body"] == "新的文字"


def test_what_the_app_sent_stays_sent(owner, seller, post, group):  # noqa: F811
    ms.merge_profile(company_of(SELLER), {"wechat_webhook": WEBHOOK})
    mailed, told, lost = draft(OWNER), draft(customer="C2"), draft(customer="C3")
    ask(owner, "POST", url(mailed, "send"), {"channel": "email", "to": STRANGER})
    ask(seller, "POST", url(told, "send"), {"channel": "wechat"})
    cid = company_of(SELLER)
    ms.mark_dunning_unknown(cid, lost, ms.claim_dunning_for_send(cid, lost, "email")["claimed_at"])
    ask(seller, "POST", url(lost, "reconcile"), {"received": True})
    for client, number, email in ((owner, mailed, OWNER), (seller, told, SELLER), (seller, lost, SELLER)):
        before = now(number, email)
        assert before["state"] == "sent"
        ask(client, "POST", url(number, "undo-sent"), status=409)
        assert now(number, email) == before


@pytest.mark.parametrize("tier", ["urge", "handoff"])
def test_not_once_there_is_something_newer_about_the_customer(seller, tier):  # noqa: F811
    cid = company_of(SELLER)
    runs = [ms.create_run(cid, "应收", kind="ar") for _ in range(3)]
    first, other = draft(run_id=runs[0]), draft(customer="C2", run_id=runs[0])
    mark(seller, first)
    mark(seller, other)
    draft(tier=tier, run_id=runs[1])
    ask(seller, "POST", url(first, "undo-sent"), status=409)
    assert now(first)["state"] == "sent"
    ask(seller, "POST", url(other, "undo-sent"))                      # another customer is no reason
    # A row that a newer check only renewed is newer too, though its number is lower.
    renewed, later = draft(customer="C3", tier=tier, run_id=runs[0]), draft(customer="C3", run_id=runs[1])
    mark(seller, later)
    assert draft(customer="C3", tier=tier, run_id=runs[2]) == renewed < later
    ask(seller, "POST", url(later, "undo-sent"), status=409)


def test_a_mail_from_before_the_rule_is_settled_and_then_marked(seller, post):  # noqa: F811
    """The two old buttons work on, whichever way holds."""
    cid = company_of(SELLER)
    for received, state in ((True, "sent"), (False, "approved")):
        number = draft(customer=f"C{received}")
        claim = ms.claim_dunning_for_send(cid, number, "email")
        ms.mark_dunning_unknown(cid, number, claim["claimed_at"])
        assert ask(seller, "POST", url(number, "reconcile"), {"received": received})["message"]["state"] == state
    message = mark(seller, number)["message"]
    assert message["channel"] == "by_hand" and message["state"] == "sent"
    with db.session_scope() as s:                 # one that a crash left on its way
        s.query(DunningMessage).filter_by(id=(stuck := draft(customer="C9"))).update(
            {"state": "sending", "updated_at": datetime.utcnow() - timedelta(minutes=6)})
    ask(seller, "POST", url(stuck, "reconcile"), {"received": False})
    mark(seller, stuck)
    assert post.mails == []
