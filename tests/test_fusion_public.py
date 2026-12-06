"""
test_fusion_public.py — what an anonymous visitor gets from Fusion: a sign-in prompt.

Fusion runs on the model keys the server owner configured, so every route needs an
account. This file pins:
  - POST /api/fusion/chat → 401 with login_required; no model is called and nothing
    is persisted;
  - GET /api/fusion/models → 401 (its `available` flags reveal which keys are set);
  - the conversation-memory routes → 401;
  - the old anonymous-teaser carry-over route is gone.
The signed-in behaviour lives in test_fusion_authenticated.py.

Network-free. Run from the project root:

    .venv/bin/python -m pytest tests/test_fusion_public.py -v
"""

import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402 — one-time, idempotent module boot
from agent_team import db  # noqa: E402
from agent_team.models import FusionConversation, FusionMessage  # noqa: E402


@pytest.fixture
def client():
    return app.app.test_client()


@pytest.fixture
def fresh_db(tmp_path):
    """Throwaway SQLite so the persistence assertions are isolated."""
    db.init_db(str(tmp_path / "brain.db"))
    yield


def test_anonymous_chat_requires_sign_in(fresh_db, client, monkeypatch):
    calls = []
    monkeypatch.setattr(app.providers, "gateway_chat",
                        lambda *a, **k: calls.append(a) or {"text": "x"})
    r = client.post("/api/fusion/chat", json={
        "text": "hi", "models": ["deepseek-v4-flash"]})
    assert r.status_code == 401
    assert r.get_json()["login_required"] is True
    assert calls == [], "no model may be called for an anonymous visitor"
    with db.session_scope() as s:
        assert s.query(FusionConversation).count() == 0
        assert s.query(FusionMessage).count() == 0


def test_anonymous_model_list_requires_sign_in(client):
    r = client.get("/api/fusion/models")
    assert r.status_code == 401
    assert "models" not in (r.get_json() or {})


def test_conversation_routes_require_login(client):
    assert client.get("/api/fusion/conversations").status_code == 401
    assert client.post("/api/fusion/conversations", json={}).status_code == 401
    assert client.get("/api/fusion/conversations/1").status_code == 401
    assert client.patch("/api/fusion/conversations/1", json={"title": "x"}).status_code == 401
    assert client.delete("/api/fusion/conversations/1").status_code == 401


def test_teaser_carry_over_route_is_gone(client):
    r = client.post("/api/fusion/conversations/import",
                    json={"messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code in (404, 405)
