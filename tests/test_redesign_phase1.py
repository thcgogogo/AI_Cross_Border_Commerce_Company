"""UI redesign Phase 1 — backend alignment acceptance tests (plan §7, tasks B1/B2).

  1. /api/meta exposes the product identity (PRODUCT_NAME / PRODUCT_TAGLINE,
     env-overridable) and the zero-prompt report goal templates (周报/月报).
  2. /api/me and the login response carry the account without any billing or
     admin fields (there are no plans, balances or founder mode).

Same isolation pattern as the Phase 8/9 suites: a throwaway SQLite DB per test
and a fresh CustomerStore wired into app.CUSTOMERS.
"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402 — module-level boot is one-time & idempotent
from agent_team import config, db, metrics_store  # noqa: E402
from agent_team.customers import CustomerStore  # noqa: E402


@pytest.fixture
def fresh_db(tmp_path):
    """A throwaway SQLite file per test — companies and runs start empty."""
    db.init_db(str(tmp_path / "brain.db"))
    yield


def _store(tmp_path, **accounts):
    """A fresh CustomerStore wired into the app, pre-loaded with {email: password}
    accounts (each with ¥100 demo credit so the balance gate stays open)."""
    store = CustomerStore(store_path=str(tmp_path / "customers.json"))
    for email, password in accounts.items():
        store.create_customer([], name=email.split("@")[0], starting_balance=100.0,
                              email=email, password=password)
    app.CUSTOMERS = store
    return store


def _login(store, email):
    """A test client with `email`'s session cookie established."""
    client = app.app.test_client()
    with client.session_transaction() as sess:
        sess["customer_id"] = store.find_by_email(email)["id"]
    return client


# ---------------------------------------------------------------------------
# (B1) /api/meta carries the product identity + the report goal templates.
# ---------------------------------------------------------------------------
def test_meta_exposes_product_identity_and_goal_templates(monkeypatch):
    client = app.app.test_client()
    meta = client.get("/api/meta").get_json()

    assert meta["product_name"] == config.product_name() != ""
    assert meta["product_tagline"] == config.product_tagline() != ""

    templates = meta["report_goal_templates"]
    assert [t["code"] for t in templates] == ["weekly", "monthly"]
    by_code = {t["code"]: t for t in templates}
    assert by_code["weekly"]["label"] == "经营周报"
    assert by_code["monthly"]["label"] == "经营月报"
    for t in templates:
        # A composed goal must be substantial enough to drive the pipeline and
        # must demand the boss-report structure, not just name the report type.
        assert len(t["goal"]) > 30
        assert "核心结论" in t["goal"]

    # The identity is env-overridable without a restart (redesign B1).
    monkeypatch.setenv("PRODUCT_NAME", "测试品牌")
    monkeypatch.setenv("PRODUCT_TAGLINE", "测试标语")
    meta2 = client.get("/api/meta").get_json()
    assert meta2["product_name"] == "测试品牌"
    assert meta2["product_tagline"] == "测试标语"


# ---------------------------------------------------------------------------
# (B2) /api/me and the login response carry is_admin.
# ---------------------------------------------------------------------------
def test_me_and_login_return_the_account_without_billing_fields(fresh_db, tmp_path):
    _store(tmp_path, **{"owner@corp.com": "password1"})
    client = app.app.test_client()
    r = client.post("/api/login", json={"email": "owner@corp.com", "password": "password1"})
    assert r.status_code == 200
    for view in (r.get_json()["customer"], client.get("/api/me").get_json()["customer"]):
        assert view["email"] == "owner@corp.com"
        for gone in ("is_admin", "balance", "spent", "usage", "key_prefix", "key_last4"):
            assert gone not in view
