"""
test_route_smoke.py — every GET route answers without a server error.

  - Every GET rule in ``app.url_map`` is requested logged out and as the owner of a
    fresh install; none may answer 5xx. Path parameters get a value that exists
    (a known 跨境 kind, a help slug) and one that does not.
  - Every SPA page serves the shell to the owner (200) and sends a logged-out visitor
    to /login (302) or serves the public shell.
  - /api/meta carries no business-era keys (plans, balances, admin, support desk) and
    never the invite list.
  - No model or network call can happen: outbound sockets raise for the whole module.

Network-free. Run from the project root:

    .venv/bin/python -m pytest tests/test_route_smoke.py -v
"""
import os
import re
import socket
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402 — one-time, idempotent module boot
from agent_team import crossborder_orchestrator, db, helpdocs  # noqa: E402
from agent_team.customers import CustomerStore  # noqa: E402

OWNER = {"name": "Owner", "email": "owner@example.com", "password": "password1"}

# Values tried for each path parameter: one that exists (where the app has a fixed
# list) and one that does not.
_KINDS = sorted(crossborder_orchestrator.REGISTRY)
_SLUGS = [slug for slug, _title in helpdocs.HELP_DOCS]
_PARAM_VALUES = {
    "kind": _KINDS + ["nope"],
    "slug": _SLUGS + ["nope"],
    "tab": ["cash", "recon", "nope"],
    "run_id": ["999999"],
    "conversation_id": ["999999"],
    "attachment_id": ["999999"],
    "job_id": ["deadbeef0000"],
    "filename": ["report.pdf"],
}

# Shell pages a logged-out visitor may load (the SPA shows its own sign-in card).
_PUBLIC_PAGES = {"/", "/login", "/agents", "/fusion", "/changelog"}
# Server-rendered pages with their own expected answer, for everyone.
_FIXED_ANSWERS = {"/help": (302, "/help/quickstart"), "/help/nope": (404, None)}

_BANNED_META_KEYS = {
    "plans", "plan", "balance", "balance_cny", "quota", "credits", "report_credits",
    "is_admin", "admin", "admin_emails", "support", "support_email",
    "support_wechat_qr_url", "signup_allowed_emails", "allowed_emails",
    "anon", "fusion_free", "payments", "cloud_base_url",
}


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Any outbound connection (a model, search, SMTP or webhook call) fails loudly."""
    def refuse(self, address, *args, **kwargs):
        if self.family == getattr(socket, "AF_UNIX", None):
            return _real_connect(self, address, *args, **kwargs)
        raise RuntimeError("network call attempted during route smoke: %r" % (address,))
    monkeypatch.setattr(socket.socket, "connect", refuse)


_real_connect = socket.socket.connect


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    db.init_db(str(tmp_path / "brain.db"))
    monkeypatch.setattr(app, "CUSTOMERS", CustomerStore())
    yield


@pytest.fixture
def owner(fresh):
    client = app.app.test_client()
    r = client.post("/api/signup", json=OWNER)
    assert r.status_code == 200, r.get_data(as_text=True)
    return client


def _expand(rule):
    """Every concrete URL to try for one url_map rule."""
    urls = [rule.rule]
    for name in rule.arguments:
        values = _PARAM_VALUES.get(name)
        assert values, "route smoke: add a test value for <%s> (%s)" % (name, rule.rule)
        nxt = []
        pattern = re.compile(r"<(?:[^:<>]+:)?%s>" % re.escape(name))
        for url in urls:
            for v in values:
                nxt.append(pattern.sub(v, url, count=1))
        urls = nxt
    return urls


def _get_urls():
    out = []
    for rule in app.app.url_map.iter_rules():
        if rule.endpoint == "static" or "GET" not in rule.methods:
            continue
        out.extend(_expand(rule))
    return sorted(set(out))


def _spa_urls():
    return sorted(url for url in _get_urls()
                  if not url.startswith("/api/") and url != "/healthz")


def test_every_get_route_logged_out_answers_without_a_server_error(fresh):
    client = app.app.test_client()
    bad = []
    for url in _get_urls():
        r = client.get(url)
        if r.status_code >= 500:
            bad.append((url, r.status_code, r.get_data(as_text=True)[:200]))
    assert not bad, bad


def test_every_get_route_as_the_owner_answers_without_a_server_error(owner):
    bad = []
    for url in _get_urls():
        r = owner.get(url)
        if r.status_code >= 500:
            bad.append((url, r.status_code, r.get_data(as_text=True)[:200]))
    assert not bad, bad


def test_spa_pages_serve_the_shell_to_the_owner(owner):
    bad = []
    for url in _spa_urls():
        r = owner.get(url)
        if url in _FIXED_ANSWERS:
            ok = _fixed_ok(url, r)
        else:
            ok = r.status_code == 200 and b"<html" in r.data.lower()
        if not ok:
            bad.append((url, r.status_code))
    assert not bad, bad


def _fixed_ok(url, r):
    status, location = _FIXED_ANSWERS[url]
    return r.status_code == status and (
        location is None or r.headers["Location"].endswith(location))


def test_spa_pages_send_a_logged_out_visitor_to_login_or_a_public_shell(fresh):
    client = app.app.test_client()
    bad = []
    for url in _spa_urls():
        r = client.get(url)
        if url in _FIXED_ANSWERS:
            ok = _fixed_ok(url, r)
        elif url in _PUBLIC_PAGES or url.startswith("/help/"):
            ok = r.status_code == 200
        else:
            ok = r.status_code == 302 and r.headers["Location"].endswith("/login")
        if not ok:
            bad.append((url, r.status_code, r.headers.get("Location")))
    assert not bad, bad


def _keys(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield str(k).lower()
            yield from _keys(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _keys(v)


def test_meta_has_no_business_era_keys_and_never_the_invite_list(fresh, monkeypatch):
    monkeypatch.setenv("SIGNUP_ALLOWED_EMAILS", "invited@example.com")
    r = app.app.test_client().get("/api/meta")
    assert r.status_code == 200
    body = r.get_json()
    assert not (set(_keys(body)) & _BANNED_META_KEYS), set(_keys(body)) & _BANNED_META_KEYS
    assert "invited@example.com" not in r.get_data(as_text=True)
    assert body["signup"]["mode"] == "first_owner"
    assert body["phone_verification"] is False
