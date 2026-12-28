"""
test_account_mail.py — the mails about accounts (agent_team/account_mail.py).

  - A seller who forgot the password gets back in alone, with a link that only went to their mailbox.
  - A stranger learns nothing: an unknown address, a blocked account and a reached limit get the same
    answer, and nothing is looked up before it has left. They cannot cancel the seller's link, fill
    the seller's mailbox or use up the mail allowance.
  - An invitation that was mailed is not shown to the owner, so its use confirms the address. One
    that failed leaves the link to copy.
  - Every new password is told to the account. No mail goes to a blocked one.
  - What was not sent stands on the owner page. No link, secret or address is in a log.
  - Without a mail server everything of step 1 works as before.

Mail goes to a pretend server on this computer, never to anybody. No real model. From the project root:

    .venv/bin/python -m pytest tests/test_account_mail.py -v
"""
import json
import logging
import os
import re
import smtplib
import sys
import threading
import time
from datetime import timedelta
from email import message_from_bytes, policy

import pytest
from aiosmtpd.controller import Controller
from sqlalchemy import select

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import access, account_mail, db, delivery, metrics_store  # noqa: E402
from agent_team.db import Base  # noqa: E402
from agent_team.models import AccountLink, Delivery  # noqa: E402
from tests.test_access import (NEW, OWNER, PASSWORD, SELLER, _history, _older, ask,  # noqa: E402,F401
                               block, browser, id_of, invite, join, owner, reset, secret, seller,
                               sign_in, signed_in)
from tests.test_signup_policy import _reset_script  # noqa: E402
from tests.test_usage_records import site  # noqa: E402,F401

LINK = re.compile(r"https://shop\.example\.com/login#(?:invite|reset)=([0-9a-f]{64})")
SITE = "https://shop.example.com"
BANNED = ("微信", "WeChat", "QQ", "二维码", "群", "网盘", "Facebook")      # Alibaba's mail service


class Post:
    """A pretend mail server. `refuse` is what it answers instead of taking a mail."""

    def __init__(self):
        self.mails, self.refuse = [], None

    async def handle_DATA(self, _server, _session, envelope):
        if self.refuse:
            return self.refuse
        self.mails.append((envelope.rcpt_tos, message_from_bytes(envelope.content, policy=policy.default)))
        return "250 OK"

    def to(self, email):
        return [m for to, m in self.mails if to == [email]]

    def last(self, email):
        return self.to(email)[-1].get_content()


class AnyPort(Controller):
    """On a free port that the system picks, so that tests can run at the same time."""

    def _trigger_server(self):
        self.port = self.server.sockets[0].getsockname()[1]
        super()._trigger_server()


@pytest.fixture
def post(monkeypatch):
    """Email is set up, and what the app does later it does at once."""
    server = Post()
    controller = AnyPort(server, hostname="127.0.0.1", port=0)
    controller.start()
    monkeypatch.setenv("SMTP_HOST", "127.0.0.1")
    monkeypatch.setenv("SMTP_PORT", str(controller.port))
    monkeypatch.setenv("SMTP_FROM", "Shop <no-reply@shop.example.com>")
    monkeypatch.setenv("APP_BASE_URL", SITE)
    monkeypatch.setattr(account_mail, "later", lambda act, *args: act(*args))
    yield server
    controller.stop()


def forgot(email, client=None, status=200):
    """Ask for a link, and let the answer leave, which is when the app starts to look."""
    r = (client or browser()).post("/api/forgot", json={"email": email})
    assert r.status_code == status, r.get_data(as_text=True)
    body = r.get_json()
    r.close()
    return body


def token_in(text):
    found = LINK.findall(text)
    assert len(found) == 1, text
    return found[0]


def new_password(token, password="password2", status=200):
    client = browser()
    ask(client, "POST", "/api/reset-link", {"token": token, "password": password}, status)
    return client


def works(token, kind="reset"):
    return browser().post("/api/link", json={"kind": kind, "token": token}).status_code == 200


def links():
    with db.session_scope() as s:
        return [(r.kind, r.email, bool(r.mailed_at)) for r in s.query(AccountLink).order_by(AccountLink.id)]


def sendings():
    with db.session_scope() as s:
        return [(d.channel, d.status) for d in s.query(Delivery).order_by(Delivery.id)]


def standing(client):
    return ask(client, "GET", "/api/owner/accounts")["mail"]


def confirmed(client):
    return {a["email"] for a in ask(client, "GET", "/api/owner/accounts")["accounts"] if a["confirmed"]}


# ---- a forgotten password -----------------------------------------------------------------------
def test_a_seller_gets_back_in_alone(owner, seller, post, monkeypatch):  # noqa: F811
    """With the real background thread, and a request that claims another host."""
    threads = []

    def later(act, *args):
        threads.append(threading.Thread(target=act, args=args))
        threads[-1].start()
    monkeypatch.setattr(account_mail, "later", later)
    assert ask(browser(), "GET", "/api/meta")["password_by_email"] is True
    r = browser().post("/api/forgot", json={"email": " B@Example.com "},
                       headers={"Host": "evil.example.org", "X-Forwarded-Host": "evil.example.org"})
    assert r.get_json() == {"ok": True}
    r.close()
    for t in threads:
        t.join(20)
    mail, = post.to(SELLER)
    text = mail.get_content()
    assert mail["Subject"] == "Tangent AI：设置新密码" and "30 分钟" in text
    assert mail["Date"] and mail["Message-ID"].endswith("@shop.example.com>")
    assert "evil" not in str(mail) and "password1" not in text
    assert confirmed(owner) == set()

    token = token_in(text)
    assert ask(browser(), "POST", "/api/link", {"kind": "reset", "token": token}) == {"email": SELLER}
    visitor = new_password(token)
    assert not signed_in(visitor) and not signed_in(seller)     # signed in by nobody, out everywhere
    new_password(token, "password3", 410)                       # once
    sign_in(SELLER, status=401)
    assert signed_in(sign_in(SELLER, "password2")) and signed_in(owner)
    assert confirmed(owner) == {SELLER}
    for t in threads:
        t.join(20)
    assert [m["Subject"] for m in post.to(SELLER)] == ["Tangent AI：设置新密码", "Tangent AI：密码已修改"]
    assert _history(owner, SELLER)[:3] == [
        "Signed in", "Set a new password with a reset link",
        "Somebody asked for a password link by email (sent)"]
    assert standing(owner)["failed"] == [] and standing(owner)["last"]["what"] == "Password notice"


def test_a_stranger_learns_nothing(owner, seller, post, monkeypatch):  # noqa: F811
    """Same words, same status, same headers; and the work starts after the answer for all."""
    block(owner, blocked=True)
    monkeypatch.setenv("RESET_MAILS_PER_ADDRESS", "1")
    forgot(OWNER)                       # its limit is reached now
    post.mails.clear()
    before, looked, waiting = links(), [], []
    monkeypatch.setattr(account_mail, "later", lambda act, *args: waiting.append((act, args)))
    find = app.CUSTOMERS.find_by_email
    monkeypatch.setattr(app.CUSTOMERS, "find_by_email", lambda email: looked.append(email) or find(email))
    answers = []
    for email in ("nobody@example.com", SELLER, OWNER):
        r = browser().post("/api/forgot", json={"email": email})
        answers.append((r.status_code, r.data, sorted(k for k in r.headers.keys())))
        assert not waiting and not looked, "something happened before the answer had left"
        r.close()
        (act, args), = waiting
        assert not looked
        act(*args)
        waiting.clear()
        looked.clear()
    assert answers[0] == answers[1] == answers[2] and answers[0][0] == 200
    assert post.mails == [] and links() == before


@pytest.mark.parametrize("email", ["", "no address", None, 5, ["b@example.com"], "x" * 320 + "@example.com"],
                         ids=["blank", "words", "none", "number", "list", "long"])
def test_what_is_no_address_is_refused_for_everybody(owner, post, email):  # noqa: F811
    forgot(email, status=400)
    assert links() == [] and sendings() == []


def test_asking_too_fast_is_refused_for_everybody(owner, seller, post, monkeypatch):  # noqa: F811
    monkeypatch.setattr(app.limiter, "enabled", True)
    app.limiter.reset()
    try:
        got = [[browser().post("/api/forgot", json={"email": e}, environ_base={"REMOTE_ADDR": ip}).status_code
                for _ in range(6)] for ip, e in (("10.0.0.1", SELLER), ("10.0.0.2", "nobody@example.com"))]
    finally:
        app.limiter.reset()
    assert got == [[200] * 5 + [429]] * 2


def test_a_stranger_cannot_cancel_a_link(owner, seller, post):  # noqa: F811
    by_owner = secret(reset(owner))
    forgot(SELLER)
    first = token_in(post.last(SELLER))
    forgot(SELLER)                      # the stranger
    second = token_in(post.last(SELLER))
    assert works(by_owner) and works(first) and works(second)
    reset(owner)                        # a newer one of the owner replaces only the owner's
    assert not works(by_owner) and works(first) and works(second)
    new_password(first)
    assert not works(second), "a link from before the new password could set another one"


@pytest.mark.parametrize("way", ["settings", "owner-link", "script"])
def test_a_new_password_ends_every_older_link(owner, seller, post, way, monkeypatch):  # noqa: F811
    forgot(SELLER)
    old = [token_in(post.last(SELLER)), secret(reset(owner))]
    if way == "settings":
        ask(seller, "POST", "/api/account/password", {"password": PASSWORD, "new_password": "password2"})
    elif way == "owner-link":
        new_password(old[1])
    else:
        _script(monkeypatch, SELLER)
    assert not any(map(works, old))
    assert signed_in(sign_in(SELLER, "password2"))
    forgot(SELLER)
    assert works(token_in(post.last(SELLER)))


def test_a_mailed_link_lasts_as_long_as_the_settings_say(owner, seller, post, monkeypatch):  # noqa: F811
    monkeypatch.setenv("RESET_MAIL_MINUTES", "10")
    forgot(SELLER)
    assert "10 分钟" in post.last(SELLER)
    with db.session_scope() as s:
        row = s.query(AccountLink).one()
        assert row.expires_at - row.created_at == timedelta(minutes=10)
        row.expires_at -= timedelta(minutes=11)
    assert not works(token_in(post.last(SELLER)))


def test_a_password_link_opens_no_invitation(owner, seller, post):  # noqa: F811
    forgot(SELLER)
    token = token_in(post.last(SELLER))
    assert not works(token, "invite") and not works(token, "forgot")
    join(browser(), token, 410)
    assert works(token)


# ---- limits -------------------------------------------------------------------------------------
def test_one_mailbox_gets_a_few_mails_a_day(owner, seller, post):  # noqa: F811
    for _ in range(8):
        assert forgot(SELLER) == {"ok": True}
    assert len(post.to(SELLER)) == 5
    assert [f["why"] for f in standing(owner)["failed"]] == [account_mail.ONE_ADDRESS]    # one note
    assert standing(owner)["last"]["why"] is None
    forgot(OWNER)                       # others are not affected
    assert len(post.to(OWNER)) == 1
    with db.session_scope() as s:
        for row in s.query(AccountLink):
            row.created_at -= timedelta(days=1)
    forgot(SELLER)
    assert len(post.to(SELLER)) == 6


def test_the_whole_site_sends_a_limited_number_a_day(owner, seller, post, monkeypatch):  # noqa: F811
    monkeypatch.setenv("RESET_MAILS_PER_DAY", "2")
    for email in (SELLER, SELLER, OWNER, OWNER):
        assert forgot(email) == {"ok": True}
    assert len(post.mails) == 2 and post.to(OWNER) == []
    assert [f["why"] for f in standing(owner)["failed"]] == [account_mail.WHOLE_SITE]
    ask(owner, "POST", "/api/owner/invitations", {"email": NEW, "by_email": True})     # the owner still can
    assert len(post.to(NEW)) == 1


def test_unknown_addresses_use_up_nothing(owner, seller, post, monkeypatch):  # noqa: F811
    monkeypatch.setenv("RESET_MAILS_PER_DAY", "1")
    for n in range(5):
        forgot(f"nobody{n}@example.com")
    assert links() == [] and sendings() == []
    forgot(SELLER)
    assert len(post.to(SELLER)) == 1


def test_many_at_the_same_moment_do_not_pass_the_limit(owner, seller, post):  # noqa: F811
    start = threading.Barrier(9)

    def go():
        start.wait()
        account_mail.forgotten(app.CUSTOMERS, SELLER)
    threads = [threading.Thread(target=go) for _ in range(9)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert len(post.to(SELLER)) == len(links()) == 5


# ---- an invitation ------------------------------------------------------------------------------
def test_an_invitation_goes_out_by_email(owner, post):  # noqa: F811
    answer = ask(owner, "POST", "/api/owner/invitations", {"email": " New@Example.com", "by_email": True})
    made = answer["made"]
    assert made["mail"] == {"sent": True, "why": None}
    assert "login#" not in json.dumps(answer), "the owner sees no link that was mailed"
    waiting, = answer["invitations"]
    assert waiting["email"] == NEW and waiting["mailed"]
    text = post.last(NEW)
    assert post.to(NEW)[0]["Subject"] == "Tangent AI：邀请你创建账户" and "7 天" in text
    visitor = browser()
    join(visitor, token_in(text))
    assert signed_in(visitor) and confirmed(owner) == {NEW}
    assert len(post.mails) == 1                         # a first password is no change


def test_a_copied_invitation_confirms_no_address(owner, post):  # noqa: F811
    made = invite(owner)
    assert "mail" not in made and post.mails == []
    join(browser(), secret(made))
    assert confirmed(owner) == set()


def test_a_newer_link_to_copy_replaces_the_mailed_one(owner, post):  # noqa: F811
    ask(owner, "POST", "/api/owner/invitations", {"email": NEW, "by_email": True})
    mailed = token_in(post.last(NEW))
    copied = secret(invite(owner))
    assert not works(mailed, "invite") and works(copied, "invite")
    waiting, = ask(owner, "GET", "/api/owner/accounts")["invitations"]
    assert waiting["mailed"] is None
    join(browser(), copied)
    assert confirmed(owner) == set()


def test_an_invitation_that_was_refused_leaves_the_link_to_copy(owner, post):  # noqa: F811
    post.refuse = "554 5.7.1 no thanks to new@example.com"
    answer = ask(owner, "POST", "/api/owner/invitations", {"email": NEW, "by_email": True})
    made = answer["made"]
    assert made["mail"] == {"sent": False, "why": account_mail._REASONS["SMTPDataError"]}
    assert links() == [("invite", NEW, False)]
    last = answer["mail"]["last"]
    assert last["what"] == "Invitation" and last["why"] == made["mail"]["why"]
    assert answer["mail"]["failed"][0]["why"] == made["mail"]["why"]
    join(browser(), secret(made))
    assert confirmed(owner) == set()


def test_an_invitation_that_may_have_gone_out_counts_as_not_sent(owner, post, monkeypatch):  # noqa: F811
    def broken(self, *a, **k):
        raise smtplib.SMTPServerDisconnected("gone")
    monkeypatch.setattr(smtplib.SMTP, "send_message", broken)
    made = ask(owner, "POST", "/api/owner/invitations", {"email": NEW, "by_email": True})["made"]
    assert made["mail"] == {"sent": False, "why": account_mail.UNCERTAIN} and secret(made)
    assert links() == [("invite", NEW, False)]
    assert standing(owner)["failed"][0]["why"] == account_mail.UNCERTAIN


@pytest.mark.parametrize("email", ["a,b@example.com", "x@example.com,y", "<x@example.com>", "x@example.com;y",
                                   "张@example.com"], ids=["comma", "two", "brackets", "semicolon", "chinese"])
def test_an_address_the_mail_header_would_read_differently_gets_no_mail(owner, post, email):  # noqa: F811
    made = ask(owner, "POST", "/api/owner/invitations", {"email": email, "by_email": True})["made"]
    assert made["mail"]["why"] == "This is not an ordinary email address." and secret(made)
    assert post.mails == []


# ---- the password changed -----------------------------------------------------------------------
def _script(monkeypatch, email, password="password2"):
    monkeypatch.setattr(db, "init_db", lambda *a, **k: None)        # it is open already
    answers = iter([password, password])
    assert _reset_script().main([email], prompt=lambda _msg: next(answers)) == 0


@pytest.mark.parametrize("way", ["settings", "owner-link", "script"])
def test_every_new_password_is_told_to_the_account(owner, seller, post, way, monkeypatch, capsys):  # noqa: F811
    if way == "settings":
        ask(seller, "POST", "/api/account/password", {"password": "wrong", "new_password": "password2"}, 403)
        assert post.mails == []
        ask(seller, "POST", "/api/account/password", {"password": PASSWORD, "new_password": "password2"})
    elif way == "owner-link":
        new_password(secret(reset(owner)))
    else:
        _script(monkeypatch, SELLER)
        assert "was told by email" in capsys.readouterr().out
    mail, = post.to(SELLER)
    assert mail["Subject"] == "Tangent AI：密码已修改" and len(post.mails) == 1
    text = mail.get_content()
    assert "忘记密码？" in text and "http" not in text and "password2" not in text


def test_the_script_says_when_the_mail_failed(owner, post, monkeypatch, capsys):  # noqa: F811
    post.refuse = "554 no"
    _script(monkeypatch, OWNER)
    assert "was not told by email" in capsys.readouterr().out
    sign_in(OWNER, "password2")


def test_a_blocked_account_gets_no_mail(owner, seller, post):  # noqa: F811
    token = secret(reset(owner))
    block(owner)
    forgot(SELLER)
    new_password(token)
    assert post.mails == [] and sendings() == []


# ---- the owner's test, and what went wrong --------------------------------------------------------
def test_the_owner_can_send_a_test(owner, seller, post):  # noqa: F811
    assert standing(owner) == {"on": True, "resets": True, "last": None, "failed": []}
    answer = ask(owner, "POST", "/api/owner/mail/test")
    assert answer["tested"] == {"sent": True, "why": None}
    assert answer["mail"]["last"]["what"] == "Test email" and answer["accounts"]
    assert [to for to, _ in post.mails] == [[OWNER]]
    post.refuse = "554 no"
    assert ask(owner, "POST", "/api/owner/mail/test")["tested"]["sent"] is False
    for client, status in ((browser(), 401), (seller, 403)):
        ask(client, "POST", "/api/owner/mail/test", None, status)
        ask(client, "POST", "/api/owner/invitations", {"email": NEW, "by_email": True}, status)
    assert len(sendings()) == 2 and links() == []


WRONG = {"nobody-answers": ({"SMTP_PORT": "1"}, "did not answer"),
         "wrong-password": ({"SMTP_USER": "x", "SMTP_PASS": "y"}, "SMTP_"),
         "no-starttls": ({"SMTP_STARTTLS": "1"}, "SMTP_STARTTLS"),
         "ssl-on-a-plain-port": ({"SMTP_SSL": "1"}, "SMTP_SSL")}


@pytest.mark.parametrize("what", WRONG)
def test_a_wrong_setting_is_named(owner, post, monkeypatch, what):  # noqa: F811
    settings, says = WRONG[what]
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    tested = ask(owner, "POST", "/api/owner/mail/test")["tested"]
    assert not tested["sent"] and says in tested["why"], tested


def test_a_fault_never_reaches_the_seller_and_is_shown_to_the_owner(owner, seller, post, monkeypatch, caplog):  # noqa: F811
    monkeypatch.undo()                  # the real `later`, but nothing is ever sent
    monkeypatch.setenv("SMTP_HOST", "127.0.0.1")
    monkeypatch.setenv("APP_BASE_URL", SITE)

    def broken(*a, **k):
        raise RuntimeError(f"{SELLER} secret")
    monkeypatch.setattr(delivery, "send_email", broken)
    assert forgot(SELLER) == {"ok": True}
    until = time.monotonic() + 10
    while time.monotonic() < until and ("mail_reset", "failed") not in sendings():
        time.sleep(0.02)
    assert standing(owner)["failed"][0]["what"] == "Password link"
    assert _history(owner, SELLER)[0] == "Somebody asked for a password link by email (not confirmed as sent)"
    monkeypatch.setattr(delivery, "_attempt", broken)
    done = threading.Event()
    account_mail.later(lambda: (done.set(), broken()))
    assert done.wait(10)
    assert SELLER not in caplog.text and "secret" not in caplog.text


def test_old_failures_leave_the_list(owner, post):  # noqa: F811
    post.refuse = "554 no"
    ask(owner, "POST", "/api/owner/mail/test")
    with db.session_scope() as s:
        s.query(Delivery).one().created_at -= timedelta(days=8)
    assert standing(owner)["failed"] == [] and standing(owner)["last"]["why"]


def test_reports_count_as_mail_too(owner, post):  # noqa: F811
    metrics_store.record_delivery("email", "failed", error="SMTP 发送失败：SMTPAuthenticationError")
    metrics_store.record_delivery("wechat", "failed", error="x")
    assert [(f["what"], "SMTP_PASS" in f["why"]) for f in standing(owner)["failed"]] == [
        ("Report or morning summary", True)]


# ---- without email ------------------------------------------------------------------------------
def test_without_a_mail_server_the_copied_links_work(owner, seller, monkeypatch):  # noqa: F811
    monkeypatch.setattr(account_mail, "later", lambda *a: pytest.fail("nothing to send"))
    monkeypatch.setattr(delivery, "send_email", lambda *a, **k: pytest.fail("sent"))
    assert ask(browser(), "GET", "/api/meta")["password_by_email"] is False
    assert standing(owner) == {"on": False, "resets": False, "last": None, "failed": []}
    assert forgot(SELLER, status=404)["code"] == "email_off"
    for path, body in (("invitations", {"email": NEW, "by_email": True}), ("mail/test", None)):
        assert "not set up" in ask(owner, "POST", f"/api/owner/{path}", body, 409)["error"]
    assert links() == [] and sendings() == []
    join(browser(), secret(invite(owner)))
    new_password(secret(reset(owner)))
    ask(sign_in(SELLER, "password2"), "POST", "/api/account/password",
        {"password": "password2", "new_password": "password3"})


def test_a_server_without_its_address_mails_no_password_link(owner, seller, post, monkeypatch):  # noqa: F811
    monkeypatch.delenv("APP_BASE_URL")
    assert account_mail.resets()                        # on one's own computer the link works
    monkeypatch.setenv("APP_ENV", "production")
    assert ask(browser(), "GET", "/api/meta")["password_by_email"] is False
    forgot(SELLER, status=404)
    assert standing(owner)["on"] and not standing(owner)["resets"]
    ask(seller, "POST", "/api/account/password", {"password": PASSWORD, "new_password": "password2"})
    assert "忘记密码" not in post.last(SELLER) and "联系站点所有者" in post.last(SELLER)


# ---- what is written where ------------------------------------------------------------------------
def test_no_link_and_no_address_is_written_down(owner, seller, site, post, caplog, monkeypatch):  # noqa: F811
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(app._ACCESS_LOG, "handlers", [caplog.handler])
    forgot(SELLER)
    forgot("typed@example.com")
    new_password(token_in(post.last(SELLER)))
    ask(owner, "POST", "/api/owner/invitations", {"email": NEW, "by_email": True})
    post.refuse = "554 no b@example.com"
    forgot(SELLER)
    ask(owner, "POST", "/api/owner/mail/test")
    tokens = LINK.findall(" ".join(m.get_content() for _, m in post.mails))
    log = [r.getMessage() for r in caplog.records if r.name != "mail.log"]      # the pretend server's own
    assert len(tokens) == 2 and any("/api/forgot" in line for line in log)
    with db.session_scope() as s:
        written = {t.name: str(s.execute(select(t)).all()) for t in Base.metadata.sorted_tables}
    files = b"".join(p.read_bytes() for p in site.rglob("*") if p.is_file())
    for token in tokens:
        assert token.encode() not in files
        assert not any(token in where for where in (*log, *written.values()))
    for where in (*log, *(written[t] for t in ("audit_log", "deliveries", "usage_events"))):
        assert SELLER not in where and NEW not in where and "login#" not in where
    assert not any("typed@example.com" in rows for rows in written.values())
    assert b"typed@example.com" not in files


def test_the_mails_are_plain_and_hold_nothing_that_was_typed(owner, seller, post, monkeypatch):  # noqa: F811
    monkeypatch.setenv("PRODUCT_NAME", "My\r\nBcc: x@example.com\nShop")
    monkeypatch.setenv("SITE_CONTACT", "WeChat: owner")
    forgot(SELLER)
    ask(owner, "POST", "/api/owner/invitations", {"email": NEW, "by_email": True})
    join(browser(), token_in(post.last(NEW)), name="点这里 http://evil.example.org")
    ask(sign_in(NEW), "POST", "/api/account/password", {"password": PASSWORD, "new_password": "password2"})
    assert [to for to, _ in post.mails] == [[SELLER], [NEW], [NEW]]
    for _, mail in post.mails:
        assert mail["Subject"].startswith("My Bcc: x@example.com Shop：") and not mail["Bcc"]
        assert mail.get_content_type() == "text/plain"
        text = mail.get_content()
        assert "evil" not in text and "{" not in text and len(text) < 500
        assert not any(word.lower() in text.lower() for word in BANNED)


def test_what_confirmed_an_address_is_kept(owner, seller, post):  # noqa: F811
    forgot(SELLER)
    new_password(token_in(post.last(SELLER)))
    forgot(SELLER)                      # never opened
    ask(owner, "POST", "/api/owner/invitations", {"email": NEW, "by_email": True})
    with db.session_scope() as s:
        ids = [i for i, in s.query(AccountLink.id)]
    for n in ids:
        _older(n, 40)
    access.prune()
    assert links() == [("forgot", SELLER, True)] and confirmed(owner) == {SELLER}
    ask(sign_in(SELLER, "password2"), "POST", "/api/account/delete", {"password": "password2"})
    assert links() == []


# ---- the pages ----------------------------------------------------------------------------------
def _page(*path):
    with open(os.path.join(ROOT, "frontend", "js", *path), encoding="utf-8") as fh:
        return fh.read()


def test_the_pages_offer_email_only_when_it_is_set_up():
    auth, join_page, settings = (_page("views", n) for n in ("auth.js", "join.js", "password.js"))
    assert "state.meta.password_by_email" in auth
    assert '$("mailForm").hidden = !mail;' in auth and '$("resetAsk").hidden = mail;' in auth
    assert 'kind === "reset" && passwordByEmail()' in join_page
    assert "passwordByEmail()" in settings
    accounts = _page("views", "owner_accounts.js")
    assert "list.mail.on ?" in accounts and "mail.on ?" in accounts and "!mail.on" in accounts
    assert "!list.local || window.confirm(" in accounts
    assert 'postJSON("/api/forgot", { email })' in _page("api.js")
