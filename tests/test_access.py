"""
test_access.py — who may come in (agent_team/access.py), decided by the owner on /owner.

  - A one-time link opens once, for its address and its purpose. Used, too old, replaced,
    withdrawn, of the other kind and never made all get the same answer, and its secret is in no
    log, no table and no copy of an account.
  - A blocked account is out of every route at once. Nothing is done or sent for it, and nothing
    is lost: unblocked, everything goes on.
  - Only the owner can do any of this, and not to their own account.
  - A new password ends the other sessions; the history says who did what.

Network-free, no real model. Run from the project root:

    .venv/bin/python -m pytest tests/test_access.py -v
"""
import json
import logging
import os
import re
import sys
import threading
import zipfile
from datetime import timedelta
from io import BytesIO

import pytest
from sqlalchemy import select, text

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import (access, config, db, delivery, file_pickup, metrics_store,  # noqa: E402
                        operator_digest)
from agent_team.customers import CustomerStore  # noqa: E402
from agent_team.db import Base  # noqa: E402
from agent_team.models import ACCOUNT_SUSPENDED, Account, AccountLink, AuditLog, Run  # noqa: E402
from tests.test_usage_records import NOTICE, names, sign_up, site  # noqa: E402,F401

OWNER, SELLER, NEW = "a@example.com", "b@example.com", "new@example.com"
PASSWORD = "password1"


@pytest.fixture
def owner(site):  # noqa: F811
    return sign_up(OWNER)


@pytest.fixture
def seller(owner):
    """The browser of a seller, who came through the old list in .env."""
    return sign_up(SELLER)


def browser():
    return app.app.test_client()


def ask(client, method, path, body=None, status=200):
    r = client.open(path, method=method, json=body)
    assert r.status_code == status, (path, r.status_code, r.get_data(as_text=True)[:300])
    return r.get_json()


def id_of(email):
    return app.CUSTOMERS.find_by_email(email)["id"]


def company_of(email):
    return metrics_store.get_or_create_company(email)


def invite(owner, email=NEW):
    return ask(owner, "POST", "/api/owner/invitations", {"email": email})["made"]


def reset(owner, email=SELLER):
    return ask(owner, "POST", f"/api/owner/accounts/{id_of(email)}/reset-link")["made"]


def block(owner, email=SELLER, blocked=True):
    return ask(owner, "POST", f"/api/owner/accounts/{id_of(email)}/blocked", {"blocked": blocked})


def secret(made):
    return made["link"].rpartition("=")[2]


def join(client, token, status=200, **more):
    return ask(client, "POST", "/api/invite",
               {"token": token, "name": "Lin", "password": PASSWORD, **more}, status)


def sign_in(email, password=PASSWORD, status=200):
    client = browser()
    ask(client, "POST", "/api/login", {"email": email, "password": password}, status)
    return client


def signed_in(client):
    return client.get("/api/usage").status_code == 200


def rows():
    """Everything in the database, as one text."""
    with db.session_scope() as s:
        return json.dumps([[str(v) for v in row] for t in Base.metadata.sorted_tables
                           for row in s.execute(select(t))])


# ---- an invitation ------------------------------------------------------------------------------
def test_a_seller_is_invited_and_signed_in(owner, monkeypatch):
    monkeypatch.delenv("SIGNUP_ALLOWED_EMAILS")
    monkeypatch.setenv("APP_BASE_URL", "https://shop.example.com/")
    cookie = f"session={owner.get_cookie('session').value}"
    answer = app.app.test_client(use_cookies=False).post(
        "/api/owner/invitations", json={"email": "  New@Example.com "},
        headers={"Host": "evil.example.org", "Cookie": cookie})
    assert answer.status_code == 200
    assert answer.headers["Cache-Control"] == "no-store"
    made = answer.get_json()["made"]
    assert re.fullmatch(r"https://shop\.example\.com/login#invite=[0-9a-f]{64}", made["link"])
    assert [i["email"] for i in answer.get_json()["invitations"]] == [NEW]

    visitor = browser()
    assert ask(visitor, "POST", "/api/link", {"kind": "invite", "token": secret(made)}) == {"email": NEW}
    joined = join(visitor, secret(made), company="Lin Trading", notice=NOTICE)["customer"]
    assert joined["email"] == NEW and signed_in(visitor)

    now = ask(owner, "GET", "/api/owner/accounts")
    assert now["invitations"] == []
    assert [(a["email"], a["name"], a["company"], a["owner"], a["blocked"])
            for a in now["accounts"]] == [(OWNER, "a", "", True, False),
                                          (NEW, "Lin", "Lin Trading", False, False)]
    assert all(a["joined"] and a["last_sign_in"] for a in now["accounts"])
    assert "sign_up" in names(company_id=company_of(NEW))
    assert signed_in(sign_in(NEW))


@pytest.mark.parametrize("notice", [None, "2020-01-01"], ids=["none", "old"])
def test_an_invited_seller_who_saw_no_notice_is_not_recorded(owner, notice):
    visitor = browser()
    join(visitor, secret(invite(owner)), notice=notice)
    standing = ask(visitor, "GET", "/api/usage")
    assert not standing["recording"] and not standing["asked"]


@pytest.mark.parametrize("email", ["", "no address", "a b@example.com", "x@y", None, 5, ["q@example.com"]],
                         ids=["blank", "words", "space", "no-dot", "none", "number", "list"])
def test_what_is_no_address_gets_no_link(owner, email):
    ask(owner, "POST", "/api/owner/invitations", {"email": email}, 400)
    assert ask(owner, "GET", "/api/owner/accounts")["invitations"] == []


def test_who_has_an_account_needs_no_invitation(owner, seller):
    made = ask(owner, "POST", "/api/owner/invitations", {"email": SELLER.upper()}, 409)
    assert "already has an account" in made["error"]


def test_an_account_made_in_another_way_ends_the_invitation(owner):
    made = invite(owner, SELLER)
    sign_up(SELLER)
    assert ask(owner, "GET", "/api/owner/accounts")["invitations"] == []
    join(browser(), secret(made), 400)
    assert len(ask(owner, "GET", "/api/owner/accounts")["accounts"]) == 2


@pytest.mark.parametrize("wrong", [{"name": " "}, {"name": 5}, {"password": "short"},
                                   {"password": None}, {"password": 12345678}],
                         ids=["no-name", "name-number", "short", "no-password", "password-number"])
def test_a_form_that_is_refused_does_not_use_up_the_link(owner, wrong):
    token = secret(invite(owner))
    visitor = browser()
    join(visitor, token, 400, **wrong)
    assert not signed_in(visitor)
    join(visitor, token)


def test_the_list_in_the_settings_file_still_works(owner):
    assert signed_in(sign_up(SELLER))
    refused = browser().post("/api/signup", json={"name": "x", "email": NEW, "password": PASSWORD})
    assert refused.status_code == 403 and refused.get_json()["code"] == "signup_closed"


# ---- links that do not work ---------------------------------------------------------------------
def _older(link_id, days):
    with db.session_scope() as s:
        row = s.get(AccountLink, link_id)
        row.created_at -= timedelta(days=days)
        row.expires_at -= timedelta(days=days)


def _used(owner):
    token = secret(invite(owner))
    join(browser(), token)
    return token


def _expired(owner):
    made = invite(owner)
    _older(made["id"], config.invite_days())
    return secret(made)


def _replaced(owner):
    first = secret(invite(owner))
    invite(owner)
    return first


def _withdrawn(owner):
    made = invite(owner)
    ask(owner, "DELETE", f"/api/owner/invitations/{made['id']}")
    return secret(made)


def _replaced_and_withdrawn(owner):
    first = secret(invite(owner))
    ask(owner, "DELETE", f"/api/owner/invitations/{invite(owner)['id']}")
    return first                    # the withdrawal of the newer one does not bring it back


GONE = {"used": _used, "expired": _expired, "replaced": _replaced, "withdrawn": _withdrawn,
        "replaced-then-withdrawn": _replaced_and_withdrawn,
        "of-the-other-kind": lambda owner: secret(reset(owner)),
        "never-made": lambda owner: "0" * 64, "cut-off": lambda owner: secret(invite(owner))[:-1],
        "blank": lambda owner: "", "none": lambda owner: None, "a-list": lambda owner: ["x"]}


@pytest.mark.parametrize("why", GONE)
def test_every_dead_link_gets_the_same_answer(owner, seller, why):
    token = GONE[why](owner)
    visitor = browser()
    answers = [ask(visitor, "POST", "/api/link", {"kind": "invite", "token": token}, 410),
               join(visitor, token, 410),
               ask(visitor, "POST", "/api/reset-link", {"token": "f" * 64, "password": PASSWORD}, 410),
               ask(visitor, "POST", "/api/link", {"kind": "gift", "token": token}, 410),
               ask(visitor, "POST", "/api/link", None, 410)]
    assert all(a == answers[0] and a["code"] == "link_gone" for a in answers)
    assert not signed_in(visitor)


def test_an_invitation_is_no_way_to_set_a_password(owner, seller):
    token = secret(invite(owner))
    ask(browser(), "POST", "/api/reset-link", {"token": token, "password": "password2"}, 410)
    join(browser(), token)


def test_links_last_as_long_as_the_settings_say(owner, seller, monkeypatch):
    def lasts(made):
        with db.session_scope() as s:
            row = s.get(AccountLink, made["id"])
            return row.expires_at - row.created_at
    assert lasts(invite(owner)) == timedelta(days=7)
    assert lasts(reset(owner)) == timedelta(hours=24)
    monkeypatch.setenv("INVITE_DAYS", "2")
    monkeypatch.setenv("RESET_LINK_HOURS", "1")
    assert lasts(invite(owner)) == timedelta(days=2)
    assert lasts(reset(owner)) == timedelta(hours=1)


def test_an_old_invitation_is_listed_as_too_old_and_can_be_made_again(owner):
    made = invite(owner)
    _older(made["id"], 8)
    assert [i["expired"] for i in ask(owner, "GET", "/api/owner/accounts")["invitations"]] == [True]
    join(browser(), secret(invite(owner)))


@pytest.mark.parametrize("kind", ["invite", "reset"])
def test_many_uses_at_the_same_moment_end_in_one(owner, seller, kind):
    token = secret(invite(owner) if kind == "invite" else reset(owner))
    start, done = threading.Barrier(6), []

    def use(n):
        store = CustomerStore()         # each one like a server process of its own
        start.wait()
        try:
            if kind == "invite":
                access.join(store, token, f"n{n}", f"password-{n}")
            else:
                access.new_password(store, token, f"password-{n}")
            done.append(n)
        except (access.LinkGone, ValueError):
            pass
    threads = [threading.Thread(target=use, args=(n,)) for n in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(done) == 1
    assert signed_in(sign_in(NEW if kind == "invite" else SELLER, f"password-{done[0]}"))


def test_the_secret_of_a_link_is_written_nowhere(owner, seller, site, caplog, monkeypatch):  # noqa: F811
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(app._ACCESS_LOG, "handlers", [caplog.handler])
    first, second = secret(invite(owner)), secret(reset(owner))
    visitor = browser()
    ask(visitor, "POST", "/api/link", {"kind": "invite", "token": first})
    join(visitor, first)
    ask(visitor, "POST", "/api/reset-link", {"token": second, "password": "password2"})
    log = caplog.text
    assert "/api/reset-link" in log             # the requests are in it, their secrets are not
    copies = b""
    for email, password in ((NEW, PASSWORD), (SELLER, "password2")):
        with zipfile.ZipFile(BytesIO(sign_in(email, password).get("/api/account/export").data)) as z:
            assert "account_links.json" in " ".join(z.namelist())
            copies += b"".join(z.read(n) for n in z.namelist())
    assert b"token_hash" not in copies and NEW.encode() in copies
    files = b"".join(p.read_bytes() for p in site.rglob("*") if p.is_file())
    for token in (first, second):
        assert token not in log and token not in rows()
        assert token.encode() not in copies and token.encode() not in files
    assert access._hash(first) in rows() and access._hash(first).encode() not in copies


# ---- a new password -----------------------------------------------------------------------------
def test_a_reset_link_sets_a_password_and_ends_every_session(owner, seller):
    token = secret(reset(owner))
    visitor = browser()
    assert ask(visitor, "POST", "/api/link", {"kind": "reset", "token": token}) == {"email": SELLER}
    ask(visitor, "POST", "/api/reset-link", {"token": token, "password": "short"}, 400)
    assert signed_in(seller)
    ask(visitor, "POST", "/api/reset-link", {"token": token, "password": "password2"})
    assert not signed_in(seller) and not signed_in(visitor)
    sign_in(SELLER, status=401)
    assert signed_in(sign_in(SELLER, "password2")) and signed_in(owner)


def test_changing_the_password_ends_the_other_sessions_only(seller):
    phone = sign_in(SELLER)
    ask(browser(), "POST", "/api/account/password",
        {"password": PASSWORD, "new_password": "password2"}, 401)
    for body, status in (({"password": "wrong-one", "new_password": "password2"}, 403),
                         ({"password": None, "new_password": "password2"}, 403),
                         ({"password": PASSWORD, "new_password": "short"}, 400),
                         ({"password": PASSWORD}, 400)):
        ask(seller, "POST", "/api/account/password", body, status)
    assert signed_in(phone)
    ask(seller, "POST", "/api/account/password",
        {"password": PASSWORD, "new_password": "password2"})
    assert signed_in(seller) and not signed_in(phone)
    sign_in(SELLER, status=401)
    assert signed_in(sign_in(SELLER, "password2"))


# ---- blocked ------------------------------------------------------------------------------------
def test_a_blocked_seller_is_out_at_once_and_comes_back_to_everything(owner, seller, monkeypatch):
    monkeypatch.setenv("SITE_CONTACT", "owner on WeChat")
    metrics_store.save_mi_watchlist(company_of(SELLER), {"category": "yoga"})
    assert {a["email"]: a["blocked"] for a in block(owner)["accounts"]} == {OWNER: False, SELLER: True}
    assert not signed_in(seller)
    said = browser().post("/api/login", json={"email": SELLER, "password": PASSWORD})
    assert said.status_code == 403 and said.get_json()["code"] == "account_blocked"
    assert "owner on WeChat" in said.get_json()["error"]
    wrong = browser().post("/api/login", json={"email": SELLER, "password": "wrong-one"})
    unknown = browser().post("/api/login", json={"email": NEW, "password": "wrong-one"})
    assert (wrong.status_code, wrong.get_json()) == (unknown.status_code, unknown.get_json())

    ask(browser(), "POST", "/api/reset-link",
        {"token": secret(reset(owner)), "password": "password2"})
    sign_in(SELLER, "password2", 403)               # a new password does not open the door

    assert not any(a["blocked"] for a in block(owner, blocked=False)["accounts"])
    assert not signed_in(seller)                    # the old session stays over
    back = sign_in(SELLER, "password2")
    assert signed_in(back)
    assert metrics_store.list_active_mi_watchlists()[0]["category"] == "yoga"


VALUES = {"filename": "x.xlsx", "asset": "x.js", "path": "x", "slug": "x"}


def _every_call():
    """Each route of the app with each of its methods."""
    for rule in app.app.url_map.iter_rules():
        url = re.sub(r"<(?:\w+:)?(\w+)>", lambda m: VALUES.get(m[1], "1"), rule.rule)
        for method in sorted(rule.methods - {"HEAD", "OPTIONS"}):
            yield method, url


def test_in_every_route_a_blocked_seller_is_a_visitor(owner, seller):
    """The session is a good one here: only the state of the account keeps it out."""
    with db.session_scope() as s:
        s.get(Account, id_of(SELLER)).status = ACCOUNT_SUSPENDED
    with seller.session_transaction() as cookie:
        kept = dict(cookie)
    assert kept["customer_id"] == id_of(SELLER)
    calls, different = 0, []
    for method, url in _every_call():
        with seller.session_transaction() as cookie:
            cookie.update(kept)
        got, visitor = (c.open(url, method=method, json={} if method != "GET" else None)
                        for c in (seller, browser()))
        calls += 1
        if (got.status_code, got.headers.get("Location")) != (
                visitor.status_code, visitor.headers.get("Location")) or got.data != visitor.data:
            different.append((method, url, got.status_code, visitor.status_code))
    assert calls > 150 and not different


JOBS = {"report": None, "engine": "threeflow", "digest": operator_digest.JOB_KIND,
        "pickup": file_pickup.JOB_KIND}


@pytest.mark.parametrize("kind", JOBS)
def test_timed_work_waits_until_the_seller_is_unblocked(owner, seller, monkeypatch, kind):
    monkeypatch.setattr(delivery, "send_email", lambda *a, **k: pytest.fail("sent"))
    company = company_of(SELLER)
    job_id = metrics_store.create_scheduled_job(company, "x", "0 8 * * *", engine_kind=JOBS[kind],
                                                delivery_channels=["email"])
    job = metrics_store.get_scheduled_job(job_id)
    block(owner)
    assert app._execute_scheduled_job(dict(job, occurrence="1"))["status"] == "skipped_blocked"
    assert metrics_store.get_scheduled_job(job_id) == job           # still on, nothing noted
    with db.session_scope() as s:
        assert not s.query(Run).filter_by(company_id=company).count()
    block(owner, blocked=False)
    status = app._execute_scheduled_job(dict(job, occurrence="2"))["status"]
    assert status and status not in ("skipped_blocked", "skipped_no_account")


def test_the_daily_market_report_leaves_a_blocked_seller_out(owner, seller, monkeypatch):
    monkeypatch.setenv("MI_ENABLED", "1")
    collected, written, sent = [], [], []
    for email in (OWNER, SELLER):
        metrics_store.save_mi_watchlist(company_of(email), {"category": email})
    monkeypatch.setattr(app.market_intel_engine, "collect_daily_intel", lambda lists: collected.append(
        [w["category"] for w in lists]) or {"period_label": "x"})
    monkeypatch.setattr(app, "_run_market_intel_for_company",
                        lambda *a, company_id, **k: written.append(company_id))
    monkeypatch.setattr(app, "_deliver_market_intel", lambda company, *a, **k: sent.append(company))
    both = [company_of(OWNER), company_of(SELLER)]
    block(owner)
    app._run_market_intel_daily()
    assert collected == [[OWNER]] and written == sent == both[:1]
    block(owner, blocked=False)
    app._run_market_intel_daily()
    assert sorted(collected[1]) == [OWNER, SELLER] and sorted(written[1:]) == sorted(sent[1:]) == both


def test_the_cash_report_leaves_a_blocked_seller_out(owner, seller, monkeypatch):
    written, sent = [], []
    company = company_of(SELLER)
    metrics_store.save_cash_settings(company, {"prefs": {"cadence": "daily"}, "active": True})
    monkeypatch.setattr(app, "_run_cash_position", lambda *a, company_id, **k: written.append(company_id))
    monkeypatch.setattr(app, "_deliver_cash_position", lambda c, *a, **k: sent.append(c))
    block(owner)
    app._run_cash_position_cadence()
    assert written == sent == []
    block(owner, blocked=False)
    app._run_cash_position_cadence()
    assert written == sent == [company]


def test_work_that_was_running_ends_without_sending(owner, seller, monkeypatch):
    sent = []
    monkeypatch.setattr(delivery, "send_email", lambda to, *a, **k: sent.append(to) or (True, None))
    company = company_of(SELLER)
    run_id = metrics_store.create_run(company, "x")
    pdf = metrics_store.report_pdf_path(company, run_id)
    os.makedirs(os.path.dirname(pdf), exist_ok=True)
    with open(pdf, "wb") as fh:
        fh.write(b"%PDF-1.4")

    def send():
        digest = delivery.deliver_digest(company_id=company, job_id=None, occurrence="x",
                                         channels=["email"], subject="s", text="t", markdown="m",
                                         recipient_email=SELLER)
        report = delivery.deliver_report(company_id=company, run_id=run_id, channels=["email"],
                                         pdf_path=pdf, report_markdown="x", recipient_email=SELLER,
                                         company_name="x")
        return [r["status"] for r in digest + report]
    block(owner)
    assert send() == ["skipped", "skipped"] and not sent
    block(owner, blocked=False)
    assert send() == ["sent", "sent"] and sent == [SELLER, SELLER]     # nothing was used up


# ---- only the owner -----------------------------------------------------------------------------
def test_nobody_but_the_owner_can_do_this(owner, seller):
    made = invite(owner)
    before = rows()
    for method, path, body in (
            ("GET", "/api/owner/accounts", None),
            ("GET", f"/api/owner/history?account={id_of(OWNER)}", None),
            ("POST", "/api/owner/invitations", {"email": "x@example.com"}),
            ("DELETE", f"/api/owner/invitations/{made['id']}", None),
            ("POST", f"/api/owner/accounts/{id_of(SELLER)}/reset-link", None),
            ("POST", f"/api/owner/accounts/{id_of(OWNER)}/reset-link", None),
            ("POST", f"/api/owner/accounts/{id_of(SELLER)}/blocked", {"blocked": True}),
            ("POST", f"/api/owner/accounts/{id_of(OWNER)}/blocked", {"blocked": True})):
        for client, status in ((browser(), 401), (seller, 403)):
            assert "@" not in json.dumps(ask(client, method, path, body, status))
    with db.session_scope() as s:
        assert s.query(AccountLink).count() == 1
        assert not s.query(Account).filter_by(status=ACCOUNT_SUSPENDED).count()
        assert s.query(AuditLog).filter_by(action="admin_action").count() == 1
    assert made["email"] in before


def test_the_owner_cannot_lock_themself_out(owner):
    for path, body in (("blocked", {"blocked": True}), ("reset-link", None)):
        ask(owner, "POST", f"/api/owner/accounts/{id_of(OWNER)}/{path}", body, 409)
    assert signed_in(owner)


def test_what_makes_no_sense_changes_nothing(owner, seller):
    for blocked in (None, "yes", 1):
        ask(owner, "POST", f"/api/owner/accounts/{id_of(SELLER)}/blocked", {"blocked": blocked}, 400)
    ask(owner, "POST", "/api/owner/accounts/cus_nobody/blocked", {"blocked": True}, 404)
    ask(owner, "POST", "/api/owner/accounts/cus_nobody/reset-link", None, 404)
    ask(owner, "GET", "/api/owner/history?account=cus_nobody", None, 404)
    ask(owner, "GET", "/api/owner/history", None, 404)
    ask(owner, "DELETE", "/api/owner/invitations/99", None, 409)
    reset_id = reset(owner)["id"]
    ask(owner, "DELETE", f"/api/owner/invitations/{reset_id}", None, 409)   # no invitation
    assert signed_in(seller)


# ---- the history --------------------------------------------------------------------------------
def _history(owner, email):
    return [line["what"] for line in ask(owner, "GET", f"/api/owner/history?account={id_of(email)}")["history"]]


def test_the_history_says_who_did_what(owner):
    withdrawn = invite(owner)
    ask(owner, "DELETE", f"/api/owner/invitations/{withdrawn['id']}")
    visitor = browser()
    join(visitor, secret(invite(owner)))
    ask(visitor, "POST", "/api/account/password", {"password": PASSWORD, "new_password": "password2"})
    block(owner, NEW)
    block(owner, NEW)                                   # already blocked: no second line
    block(owner, NEW, False)
    ask(browser(), "POST", "/api/reset-link",
        {"token": secret(reset(owner, NEW)), "password": "password3"})
    sign_in(NEW, "password3")
    metrics_store.write_audit(id_of(NEW), "download", "1.2.3.4", detail="secret-file.xlsx")
    lines = _history(owner, NEW)
    assert lines == ["Signed in", "Set a new password with a reset link",
                     f"You made a reset link for {NEW}", f"You unblocked {NEW}", f"You blocked {NEW}",
                     "Changed the password in Settings", "Signed up", f"You invited {NEW}"]
    assert _history(owner, OWNER) == [
        f"You made a reset link for {NEW}", f"You unblocked {NEW}", f"You blocked {NEW}",
        f"You invited {NEW}", f"You withdrew the invitation for {NEW}", f"You invited {NEW}",
        "Signed up"]


def test_the_security_log_names_no_address(owner, seller):
    invite(owner)
    block(owner)
    with db.session_scope() as s:
        notes = " ".join(d or "" for d, in s.query(AuditLog.detail))
    assert "block cus_" in notes and "invite link:" in notes
    assert "@" not in notes and "login#" not in notes


# ---- what stays ---------------------------------------------------------------------------------
def test_dead_links_are_forgotten_after_a_month(owner, seller):
    old = {"unused": invite(owner, "one@example.com"), "reset": reset(owner)}
    used = invite(owner)
    join(browser(), secret(used))
    for made in (*old.values(), used):
        _older(made["id"], 40)
    fresh = invite(owner, "two@example.com")
    app._run_usage_nightly()
    with db.session_scope() as s:
        assert {i for i, in s.query(AccountLink.id)} == {used["id"], fresh["id"]}


def test_a_deleted_account_takes_its_links_with_it(owner):
    unused = invite(owner, SELLER)                      # the seller came through the list instead
    seller = sign_up(SELLER)
    reset(owner)
    other = invite(owner)
    ask(seller, "POST", "/api/account/delete", {"password": PASSWORD})
    with db.session_scope() as s:
        assert [i for i, in s.query(AccountLink.id)] == [other["id"]]
        assert s.execute(text("select count(*) from accounts")).scalar() == 1
    assert SELLER not in rows()
    assert unused["id"] != other["id"]
    assert "You invited an account that is gone" in _history(owner, OWNER)
