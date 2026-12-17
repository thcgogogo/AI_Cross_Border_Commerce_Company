"""Historical-import recovery: retry only failed files; survive a restart.

  - A file that errors is retried without re-extracting files whose metrics are
    already stored (no duplicate rows in the company brain).
  - The job record is persisted (parsed inputs encrypted through the normal
    upload crypto path) so a restart reports "interrupted" instead of 404 and a
    human can retry the unfinished files. Nothing resumes automatically.
  - Ownership, anonymous access and concurrent-retry guards still apply.

Network-free. Run from the project root:
    .venv/bin/python -m pytest tests/test_import_recovery.py -v
"""
import json
import os
import sys
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import db, metrics_store  # noqa: E402
from agent_team.customers import CustomerStore  # noqa: E402
from agent_team.models import Metric  # noqa: E402


class _ExtractRouter:
    """Deterministic extraction router. A marker in the file text makes that
    extraction raise (simulating a model/API failure)."""

    fusion_enabled = True
    last_stop_reason = None

    def __init__(self, fail=()):
        self.fail = set(fail)
        self.trace = []
        self.cost_listener = None

    def complete(self, **kwargs):
        text = kwargs.get("user_content", "")
        for marker in self.fail:
            if marker in text:
                raise RuntimeError("simulated outage")
        period = "2026-01" if "ok data" in text else "2026-02"
        return json.dumps([{
            "metric_name": "total_sales", "metric_name_cn": "总销售额",
            "value": 1000, "unit": "CNY", "period_label": period,
            "dimension": None, "source_file": "import.csv", "source_detail": None,
        }])


@pytest.fixture
def fresh_db(tmp_path, monkeypatch):
    db.init_db(str(tmp_path / "recovery.db"))
    monkeypatch.setattr(app, "UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setattr(metrics_store, "REPORTS_DIR", str(tmp_path / "reports"))
    yield


def _metrics():
    with db.session_scope() as session:
        return list(session.query(Metric).all())


def test_retry_resumes_only_the_failed_file_without_duplicating_metrics(fresh_db):
    cid = metrics_store.get_or_create_company("owner@recover.test", company_name="RecoverCo")
    files = [("ok.csv", "ok data"), ("bad.csv", "bad data")]
    job = {
        "job_id": "imp-1", "status": "running", "total": 2, "done": 0, "cost": 0.0,
        "files": [{"name": name, "status": "pending", "metrics": 0} for name, _ in files],
    }

    app._run_import_job(job, None, cid, files, llm=_ExtractRouter(fail={"bad data"}))
    assert job["status"] == "error"
    assert [f["status"] for f in job["files"]] == ["done", "error"]
    assert len(_metrics()) == 1

    # Human-triggered retry of just the failed file.
    job["files"][1]["status"] = "pending"
    job["files"][1].pop("error", None)
    app._run_import_job(job, None, cid, files, llm=_ExtractRouter(), only_indices=[1])

    assert job["status"] == "done"
    assert job["done"] == 2
    assert all(f["status"] == "done" and not f.get("error") for f in job["files"])
    rows = _metrics()
    assert len(rows) == 2
    assert {row.period_label for row in rows} == {"2026-01", "2026-02"}


def test_persisted_job_survives_restart_and_keeps_inputs_encrypted(fresh_db, monkeypatch):
    from cryptography.fernet import Fernet

    monkeypatch.setenv("FERNET_KEYS", Fernet.generate_key().decode())
    job_id = "a" * 12
    job = {
        "job_id": job_id, "company_id": 7, "customer_id": 3, "status": "running",
        "total": 2, "done": 1, "cost": 1.5, "run_id": 9,
        "files": [{"name": "a.csv", "status": "done", "metrics": 2},
                  {"name": "b.csv", "status": "working", "metrics": 0}],
        "_inputs": [("a.csv", "secret a"), ("b.csv", "secret b")],
        "_onboarding": True,
    }
    app._persist_import_job(job)
    path = app._import_job_path(job_id)
    raw = open(path, "rb").read()
    assert b"secret" not in raw                       # parsed customer text is encrypted

    app.IMPORT_JOBS.pop(job_id, None)
    loaded = app._load_import_job(job_id)
    assert loaded["status"] == "interrupted"
    assert loaded["files"][1]["status"] == "error"
    assert loaded["_inputs"] == [("a.csv", "secret a"), ("b.csv", "secret b")]
    assert loaded["_onboarding"] is True

    public = app._public_import_job(loaded)
    assert "company_id" not in public and "customer_id" not in public
    assert "_inputs" not in public and "secret" not in json.dumps(public)
    assert public["can_retry"] is True

    app._delete_import_job(job)
    assert app._load_import_job(job_id) is None


@pytest.fixture
def api_env(fresh_db, monkeypatch, tmp_path):
    store = CustomerStore()
    store.create_account("Owner", "owner@recover.test", "password1")
    store.create_account("Other", "other@recover.test", "password1")
    monkeypatch.setattr(app, "CUSTOMERS", store)
    owner = store.find_by_email("owner@recover.test")
    other = store.find_by_email("other@recover.test")
    cid = metrics_store.get_or_create_company("owner@recover.test", company_name="RecoverCo")
    metrics_store.get_or_create_company("other@recover.test", company_name="OtherCo")
    yield store, owner, other, cid
    for job_id in list(app.IMPORT_JOBS):
        if job_id in ("b" * 12, "c" * 12):
            app.IMPORT_JOBS.pop(job_id, None)


def _client(email):
    client = app.app.test_client()
    with client.session_transaction() as session:
        session["customer_id"] = app.CUSTOMERS.find_by_email(email)["id"]
    return client


def test_retry_endpoint_guards_and_processes_only_failed_files(api_env, monkeypatch):
    store, owner, other, cid = api_env
    job_id = "b" * 12
    job = {
        "job_id": job_id, "company_id": cid, "customer_id": owner["id"],
        "status": "error", "total": 2, "done": 2, "cost": 0.0,
        "files": [{"name": "a.csv", "status": "done", "metrics": 2},
                  {"name": "b.csv", "status": "error", "metrics": 0, "error": "outage"}],
        "_inputs": [("a.csv", "ok data"), ("b.csv", "bad data")],
        "_onboarding": True,
    }
    app.IMPORT_JOBS[job_id] = job
    calls = []

    def fake_runner(job_, customer_id, company_id, files, llm=None,
                    onboarding_step=False, only_indices=None):
        calls.append({"customer_id": customer_id, "company_id": company_id,
                      "files": files, "onboarding": onboarding_step,
                      "only_indices": only_indices})
        job_["files"][1]["status"] = "done"
        job_["done"] = 2
        job_["status"] = "done"

    monkeypatch.setattr(app, "_run_import_job", fake_runner)
    assert app.app.test_client().post(
        f"/api/company-brain/import/{job_id}/retry").status_code == 401
    assert _client("other@recover.test").post(
        f"/api/company-brain/import/{job_id}/retry").status_code == 404

    response = _client("owner@recover.test").post(
        f"/api/company-brain/import/{job_id}/retry")
    assert response.status_code == 200 and response.get_json()["retrying"] == 1
    deadline = time.monotonic() + 3
    while not calls and time.monotonic() < deadline:
        time.sleep(0.01)
    assert calls and calls[0]["only_indices"] == [1]
    assert calls[0]["customer_id"] == owner["id"]
    assert calls[0]["onboarding"] is True

    assert _client("owner@recover.test").post(
        f"/api/company-brain/import/{job_id}/retry").status_code == 409


def test_status_after_restart_is_interrupted_and_retryable(api_env, monkeypatch):
    store, owner, other, cid = api_env
    job_id = "c" * 12
    app._persist_import_job({
        "job_id": job_id, "company_id": cid, "customer_id": owner["id"],
        "status": "running", "total": 2, "done": 1, "cost": 0.0,
        "files": [{"name": "a.csv", "status": "done", "metrics": 2},
                  {"name": "b.csv", "status": "working", "metrics": 0}],
        "_inputs": [("a.csv", "ok data"), ("b.csv", "bad data")],
    })
    app.IMPORT_JOBS.pop(job_id, None)
    body = _client("owner@recover.test").get(
        f"/api/company-brain/import/{job_id}").get_json()
    assert body["status"] == "interrupted" and body["can_retry"] is True
    assert "company_id" not in body and "_inputs" not in body
    assert _client("other@recover.test").get(
        f"/api/company-brain/import/{job_id}").status_code == 404

    monkeypatch.setattr(app, "_run_import_job", lambda *a, **k: None)
    response = _client("owner@recover.test").post(
        f"/api/company-brain/import/{job_id}/retry")
    assert response.status_code == 200 and response.get_json()["retrying"] == 1
