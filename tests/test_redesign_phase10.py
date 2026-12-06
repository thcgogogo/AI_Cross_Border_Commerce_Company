"""UI redesign Phase 10 — final polish + Definition-of-Done hardening.

What this suite pins down:

  A6. The dead "余额不足" customer delivery path is RETIRED: the notice helpers
      are gone from the delivery module.
  DoD. /api/meta carries no pricing or model-catalog machinery, and a failed
      run shows its real error to the person running the install — with
      key-shaped strings redacted and the length capped.

(A5 — the /api/me per-model identity strip — is asserted as an extension of
the phase-8 A2 test, next to the original strip assertions.)

Same isolation pattern as the phase-5/8 suites: a fresh CustomerStore wired
into app.CUSTOMERS, a throwaway SQLite DB, storage dirs redirected into tmp.
"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402 — module-level boot is one-time & idempotent
from agent_team import db, delivery, metrics_store  # noqa: E402
from agent_team.customers import CustomerStore  # noqa: E402
from agent_team.memory import SharedMemory  # noqa: E402

OWNER = "owner@corp.com"


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Fresh DB + customer store + tmp storage dirs; returns shared handles."""
    db.init_db(str(tmp_path / "phase10.db"))
    monkeypatch.setattr(app, "MEMORY_DIR", str(tmp_path / "mem"))
    monkeypatch.setattr(app, "OUTPUT_DIR", str(tmp_path / "outputs"))
    monkeypatch.setattr(metrics_store, "UPLOADS_DIR", str(tmp_path / "uploads"))
    monkeypatch.setattr(metrics_store, "REPORTS_DIR", str(tmp_path / "reports"))
    store = CustomerStore(store_path=str(tmp_path / "customers.json"))
    store.create_customer([], name="Owner", starting_balance=1000.0,
                          email=OWNER, password="password1")
    monkeypatch.setattr(app, "CUSTOMERS", store)
    company_id = metrics_store.get_or_create_company(OWNER, company_name="OwnerCo")
    return {"store": store, "company_id": company_id,
            "mem_dir": str(tmp_path / "mem")}


# ===========================================================================
# A6 — the "余额不足" delivery notice is gone
# ===========================================================================
def test_insufficient_balance_machinery_is_gone_from_delivery():
    # The module no longer carries the machinery copy or its sender — the
    # only way "余额不足" could reach a customer again is by re-adding code.
    assert not hasattr(delivery, "INSUFFICIENT_BALANCE_MSG")
    assert not hasattr(delivery, "notify_insufficient_balance")


# ===========================================================================
# DoD sweep — /api/meta machinery is founder-only
# ===========================================================================
def _client_for(store, email):
    client = app.app.test_client()
    with client.session_transaction() as sess:
        sess["customer_id"] = store.find_by_email(email)["id"]
    return client


def test_api_meta_has_no_pricing_or_catalog_machinery(env):
    for client in (app.app.test_client(),                 # anonymous
                   _client_for(env["store"], OWNER)):     # signed in
        resp = client.get("/api/meta")
        meta = resp.get_json()
        for field in ("kinds", "kind_order", "usd_to_cny", "start_balance_cny",
                      "single_report_price_yuan", "currency", "currency_symbol"):
            assert field not in meta, field
        raw = resp.get_data(as_text=True)
        for needle in ("token", "1M", "start_balance", "price"):
            assert needle not in raw, needle
        assert meta["product_name"]
        assert meta["report_goal_templates"]


# ===========================================================================
# DoD sweep — a failed run's raw provider error never reaches a customer
# ===========================================================================
RAW_ERROR = ("LLMError: Claude API error (200): {'type': 'error', 'error': "
             "{'type': 'overloaded_error', 'message': 'Overloaded'}, "
             "'request_id': 'req_011Cxxxx'}")


def _failed_job(env, job_id="job10err"):
    memory = SharedMemory(job_id, store_dir=env["mem_dir"], goal="生成上周经营周报")
    memory.set_company_id(env["company_id"])
    memory.log("system", "Job created. Goal logged. 1 file(s) attached.", type="info")
    memory.log("report_writer", "Hit an error: %s" % RAW_ERROR, type="error")
    memory.set_error(RAW_ERROR)
    return memory


def test_run_error_is_shown_to_the_owner(env):
    # Self-hosted: the person reading the error is the one who can fix it (a bad
    # key, an empty provider balance, an overloaded upstream) — so it is shown.
    _failed_job(env)
    client = _client_for(env["store"], OWNER)
    snap = client.get("/api/status/job10err").get_json()
    assert snap["status"] == "error"
    assert "overloaded_error" in snap["error"]
    assert any("overloaded_error" in a["message"] and a["message"].startswith("生成失败")
               for a in snap["activity"])


def test_run_error_redacts_keys_and_caps_length(env):
    key = "sk-" + "a1B2c3D4e5" * 4
    memory = SharedMemory("job10key", store_dir=env["mem_dir"], goal="生成上周经营周报")
    memory.set_company_id(env["company_id"])
    memory.log("report_writer", "Hit an error: 401 Incorrect API key provided: %s" % key,
               type="error")
    memory.set_error("AuthenticationError: Incorrect API key provided: %s %s"
                     % (key, "上游返回了很长的错误说明 " * 200))
    client = _client_for(env["store"], OWNER)
    resp = client.get("/api/status/job10key")
    raw = resp.get_data(as_text=True)
    assert key not in raw and "a1B2c3D4e5" not in raw
    snap = resp.get_json()
    assert "[redacted]" in snap["error"] and "Incorrect API key" in snap["error"]
    assert len(snap["error"]) == app._RUN_ERROR_MAX_CHARS + 1 and snap["error"].endswith("…")
