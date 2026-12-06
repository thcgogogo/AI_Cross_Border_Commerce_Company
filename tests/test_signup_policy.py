"""
test_signup_policy.py — who may create an account on a self-hosted install.

  - Fresh install: the first sign-up becomes the owner (/api/meta signup.mode is
    "first_owner"); after that sign-up is closed (403 signup_closed) unless the
    email is listed in SIGNUP_ALLOWED_EMAILS (mode "invite_only").
  - The "only the first account" rule is re-checked inside the insert transaction
    (and on Postgres under an advisory lock), so racing sign-ups make one owner.
  - /api/meta never lists the invited emails.
  - SMS is off by default: /api/send-code and /api/reset-password answer 404
    sms_disabled and sign-up asks for no phone; a closed site spends no SMS code.
  - Existing accounts keep logging in while sign-up is closed.
  - scripts/reset_password.py resets a password on the server.

Network-free. Run from the project root:

    .venv/bin/python -m pytest tests/test_signup_policy.py -v
"""
import importlib.util
import os
import sys
import threading

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402 — one-time, idempotent module boot
from agent_team import config, db, metrics_store  # noqa: E402
from agent_team import customers as customers_module  # noqa: E402
from agent_team.customers import CustomerStore, SignupClosed  # noqa: E402
from agent_team.models import AUDIT_PASSWORD_CHANGE, CODE_SIGNUP, Account  # noqa: E402


@pytest.fixture
def fresh_db(tmp_path):
    db.init_db(str(tmp_path / "brain.db"))
    yield


@pytest.fixture
def client(fresh_db, monkeypatch):
    monkeypatch.setattr(app, "CUSTOMERS", CustomerStore())
    return app.app.test_client()


def _signup(email, password="password1", name="Seller", **extra):
    """Sign up from a brand-new browser."""
    return app.app.test_client().post("/api/signup", json={
        "name": name, "email": email, "password": password, **extra})


def _mode(client):
    return client.get("/api/meta").get_json()["signup"]["mode"]


def _account_count():
    with db.session_scope() as s:
        return s.query(Account).count()


# ---------------------------------------------------------------------------
# Owner first, then closed or invite-only
# ---------------------------------------------------------------------------
def test_first_signup_becomes_the_owner_then_signup_closes(client):
    assert _mode(client) == "first_owner"

    r = client.post("/api/signup", json={
        "name": "Owner", "email": " Owner@Example.com ", "password": "password1"})
    assert r.status_code == 200
    customer = r.get_json()["customer"]
    assert customer["email"] == "owner@example.com"
    assert set(customer) == {"id", "name", "email", "company", "created_at"}
    assert "api_key" not in r.get_json()
    assert client.get("/api/me").get_json()["customer"]["email"] == "owner@example.com"
    assert _mode(client) == "closed"

    r = _signup("stranger@example.com")
    assert r.status_code == 403
    assert r.get_json()["code"] == "signup_closed"
    assert _account_count() == 1


def test_invited_emails_can_sign_up(client, monkeypatch):
    assert _signup("owner@example.com").status_code == 200
    monkeypatch.setenv("SIGNUP_ALLOWED_EMAILS", " Partner@Example.com ; helper@example.com")
    assert _mode(client) == "invite_only"

    assert _signup("partner@example.COM").status_code == 200
    r = _signup("nobody@example.com")
    assert r.status_code == 403
    assert r.get_json()["code"] == "signup_closed"
    # An invited email that already has an account is an ordinary duplicate.
    assert _signup("partner@example.com").status_code == 400
    assert _account_count() == 2


def test_meta_never_lists_the_invited_emails(client, monkeypatch):
    monkeypatch.setenv("SIGNUP_ALLOWED_EMAILS", "secret-partner@example.com")
    assert "secret-partner" not in client.get("/api/meta").get_data(as_text=True)


def test_signup_allowed_emails_parsing(monkeypatch):
    monkeypatch.setenv("SIGNUP_ALLOWED_EMAILS", "A@x.com, b@Y.org;c@z.io  d@w.net,,")
    assert config.signup_allowed_emails() == {"a@x.com", "b@y.org", "c@z.io", "d@w.net"}
    monkeypatch.setenv("SIGNUP_ALLOWED_EMAILS", "   ")
    assert config.signup_allowed_emails() == frozenset()


def test_existing_accounts_keep_logging_in_while_signup_is_closed(client):
    store = CustomerStore()
    store.create_account("Owner", "owner@example.com", "password1")
    store.create_account("Earlier", "earlier@example.com", "password1")
    assert _mode(client) == "closed"
    r = client.post("/api/login", json={"email": "earlier@example.com",
                                        "password": "password1"})
    assert r.status_code == 200
    assert r.get_json()["customer"]["email"] == "earlier@example.com"


# ---------------------------------------------------------------------------
# One owner even when sign-ups race
# ---------------------------------------------------------------------------
def test_only_if_first_is_rechecked_inside_the_insert(fresh_db):
    """The route's count check can race; the store checks again in the transaction."""
    store = CustomerStore()
    store.create_account("Owner", "owner@example.com", "password1", only_if_first=True)
    with pytest.raises(SignupClosed):
        store.create_account("Late", "late@example.com", "password1", only_if_first=True)
    assert _account_count() == 1


def test_concurrent_first_signups_create_one_owner(fresh_db):
    store = CustomerStore()
    barrier = threading.Barrier(4)
    results = []

    def attempt(i):
        barrier.wait()
        try:
            store.create_account(f"S{i}", f"s{i}@example.com", "password1",
                                 only_if_first=True)
            results.append("created")
        except SignupClosed:
            results.append("closed")

    threads = [threading.Thread(target=attempt, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == ["closed", "closed", "closed", "created"]
    assert _account_count() == 1


def test_first_signup_lock_is_a_postgres_advisory_lock():
    """Several gunicorn workers share Postgres: the first-account check runs under a
    transaction-scoped advisory lock there (SQLite needs none: one writer at a time)."""
    def fake_session(dialect_name, calls):
        dialect = type("Dialect", (), {"name": dialect_name})()
        bind = type("Bind", (), {"dialect": dialect})()
        return type("Session", (), {
            "get_bind": lambda self: bind,
            "execute": lambda self, stmt, params=None: calls.append((str(stmt), params)),
        })()

    calls = []
    customers_module._lock_first_signup(fake_session("postgresql", calls))
    assert len(calls) == 1 and "pg_advisory_xact_lock" in calls[0][0]

    calls = []
    customers_module._lock_first_signup(fake_session("sqlite", calls))
    assert calls == []


# ---------------------------------------------------------------------------
# SMS: off by default
# ---------------------------------------------------------------------------
def test_sms_is_off_by_default(client):
    assert client.get("/api/meta").get_json()["phone_verification"] is False

    r = client.post("/api/send-code", json={"phone": "13800000001", "purpose": "signup"})
    assert r.status_code == 404
    assert r.get_json()["code"] == "sms_disabled"

    r = client.post("/api/reset-password", json={
        "email": "owner@example.com", "code": "123456", "new_password": "password2"})
    assert r.status_code == 404
    assert r.get_json()["code"] == "sms_disabled"

    # Sign-up asks for no phone or code.
    assert _signup("owner@example.com").status_code == 200


def test_closed_signup_spends_no_sms_code(client, monkeypatch):
    monkeypatch.setenv("PHONE_VERIFICATION", "1")
    CustomerStore().create_account("Owner", "owner@example.com", "password1")
    phone = "13800000009"
    metrics_store.issue_phone_code(phone, CODE_SIGNUP, "123456")

    r = _signup("stranger@example.com", phone=phone, code="123456")
    assert r.status_code == 403
    assert r.get_json()["code"] == "signup_closed"
    # The code was never checked, so it is still good.
    verdict = metrics_store.verify_phone_code(phone, CODE_SIGNUP, "123456",
                                              config.SMS_MAX_VERIFY_ATTEMPTS)
    assert verdict["ok"] is True


# ---------------------------------------------------------------------------
# scripts/reset_password.py
# ---------------------------------------------------------------------------
def _reset_script():
    spec = importlib.util.spec_from_file_location(
        "reset_password_script", os.path.join(ROOT, "scripts", "reset_password.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def cli_store(tmp_path, monkeypatch):
    """The script opens the database named by the environment, like the app does."""
    previous = db.DB_PATH
    monkeypatch.setenv("COMPANY_BRAIN_DB", str(tmp_path / "cli.db"))
    db.init_db()
    yield CustomerStore()
    db.init_db(previous)


def test_reset_password_cli_sets_password_and_logs_out_everywhere(cli_store):
    account = cli_store.create_account("Owner", "owner@example.com", "old-password")
    old_token = cli_store.current_session_token(account["id"])
    answers = iter(["new-password-1", "new-password-1"])

    rc = _reset_script().main([" Owner@Example.com "], prompt=lambda _msg: next(answers))

    assert rc == 0
    assert cli_store.verify_login("owner@example.com", "new-password-1")
    assert cli_store.verify_login("owner@example.com", "old-password") is None
    assert cli_store.current_session_token(account["id"]) != old_token
    rows = metrics_store.list_audit(account_id=account["id"], action=AUDIT_PASSWORD_CHANGE)
    assert len(rows) == 1


@pytest.mark.parametrize("email, answers", [
    ("nobody@example.com", ["new-password-1", "new-password-1"]),   # unknown account
    ("owner@example.com", ["short", "short"]),                      # under 8 characters
    ("owner@example.com", ["new-password-1", "new-password-2"]),    # entries differ
])
def test_reset_password_cli_refuses_without_changing_anything(cli_store, email, answers):
    account = cli_store.create_account("Owner", "owner@example.com", "old-password")
    old_token = cli_store.current_session_token(account["id"])
    entries = iter(answers)

    rc = _reset_script().main([email], prompt=lambda _msg: next(entries))

    assert rc == 1
    assert cli_store.verify_login("owner@example.com", "old-password")
    assert cli_store.current_session_token(account["id"]) == old_token
