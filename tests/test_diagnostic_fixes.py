"""
test_diagnostic_fixes.py — regressions for bugs found in the open-source diagnostic
sweep (2026-12-07). Each test failed before its fix.

  - A 市场情报 / 现金位置 delivery is not a scheduled job's delivery: it must not write
    the run's in-memory job id (a hex string) into deliveries.job_id, an integer
    foreign key to scheduled_jobs (Postgres rejects the insert after the email went
    out, so the delivery is never logged and a second channel is skipped).
  - `python app.py` must not load .env behind config.load_env()'s back: Flask's
    app.run() calls flask.cli.load_dotenv() by default, which ignores SKIP_DOTENV
    and handed a "no keys" smoke run every real key in the developer's .env.
  - 市场情报 is off until MI_ENABLED=1, so no daily pool is ever collected. The page
    must be able to tell (watchlist GET → enabled) and 立即生成 must say the feature
    is off, not promise "系统每天早 8 点自动采集" forever.
  - A 定时任务's fixed files must be the account's own uploads, a server-made 跨境
    pin, or inside a folder the owner listed in TANGENT_WORKSPACE_ROOTS. Before, any
    signed-in (e.g. invited) account could pin "/srv/app/.env" and have its
    contents sent to the model providers and emailed back in the report.

Network-free. Run from the project root:

    .venv/bin/python -m pytest tests/test_diagnostic_fixes.py -v
"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402 — one-time, idempotent module boot
from agent_team import db  # noqa: E402
from agent_team import metrics_store as ms  # noqa: E402
from agent_team.customers import CustomerStore  # noqa: E402
from agent_team.models import Delivery  # noqa: E402


@pytest.fixture
def fresh_db(tmp_path, monkeypatch):
    db.init_db(str(tmp_path / "brain.db"))
    monkeypatch.setattr(ms, "REPORTS_DIR", str(tmp_path / "reports"))
    yield


class _Mem:
    """The bits of a run Memory the delivery helpers read."""
    job_id = "ca1af7227cdb"     # the in-memory run key: 12 hex chars, NOT a scheduled job

    def snapshot(self):
        return {"final_report": "# 报告\n\n本周核心结论：一切正常。"}


def _delivery_job_ids():
    with db.session_scope() as s:
        return [d.job_id for d in s.query(Delivery).order_by(Delivery.id)]


@pytest.mark.parametrize("deliver", ["_deliver_market_intel", "_deliver_cash_position"])
def test_workflow_delivery_does_not_store_the_run_key_as_a_scheduled_job_id(
        fresh_db, monkeypatch, deliver):
    cid = ms.get_or_create_company("boss@corp.com", company_name="店铺")
    run_id = ms.create_run(cid, "goal")
    monkeypatch.setattr(app.delivery, "send_email", lambda *a, **k: (True, None))

    getattr(app, deliver)(cid, run_id, "店铺", _Mem())

    job_ids = _delivery_job_ids()
    assert job_ids, "a delivery row is recorded"
    assert job_ids == [None] * len(job_ids)


def test_python_app_py_never_lets_flask_load_dotenv(monkeypatch, tmp_path):
    """The `python app.py` entry point: .env is loaded only by config.load_env()
    (which honors SKIP_DOTENV), never by Flask's own app.run() loader."""
    import flask.cli

    calls = []
    monkeypatch.setattr(flask.cli, "load_dotenv", lambda *a, **k: calls.append(a) or True)
    started = {}

    def fake_serve(*args, **kwargs):
        # What Flask.run does first: load .env unless told not to.
        if flask.helpers.get_load_dotenv(kwargs.get("load_dotenv", True)):
            flask.cli.load_dotenv()
        started.update(kwargs)

    monkeypatch.setattr(app.app, "run", fake_serve)
    monkeypatch.setattr(app, "_check_api_key", lambda: (True, "ok"))
    monkeypatch.setenv("RUN_SCHEDULER", "0")
    monkeypatch.setenv("PORT", "8765")

    app.main()

    assert started.get("port") == 8765
    assert calls == [], "Flask loaded .env on its own"


def _owner_client(monkeypatch):
    monkeypatch.setattr(app, "CUSTOMERS", CustomerStore())
    client = app.app.test_client()
    r = client.post("/api/signup", json={"name": "Owner", "email": "owner@example.com",
                                         "password": "password1"})
    assert r.status_code == 200
    return client


def test_market_intel_says_it_is_off_when_mi_enabled_is_unset(fresh_db, monkeypatch):
    monkeypatch.delenv("MI_ENABLED", raising=False)
    client = _owner_client(monkeypatch)
    assert client.get("/api/market-intel/watchlist").get_json()["enabled"] is False
    client.post("/api/market-intel/watchlist", json={
        "platforms": ["amazon"], "markets": ["US"], "categories": ["家居"]})

    r = client.post("/api/market-intel/run", json={})

    body = r.get_json()
    assert r.status_code == 409
    assert body.get("code") == "mi_disabled"
    assert "MI_ENABLED" in body["error"]


def test_market_intel_without_a_pool_yet_still_explains_the_daily_collection(
        fresh_db, monkeypatch):
    monkeypatch.setenv("MI_ENABLED", "1")
    client = _owner_client(monkeypatch)
    assert client.get("/api/market-intel/watchlist").get_json()["enabled"] is True
    client.post("/api/market-intel/watchlist", json={
        "platforms": ["amazon"], "markets": ["US"], "categories": ["家居"]})

    r = client.post("/api/market-intel/run", json={})

    assert r.status_code == 409
    assert r.get_json().get("code") != "mi_disabled"


def _secret_file(tmp_path):
    secret = tmp_path / "outside" / ".env"
    secret.parent.mkdir()
    secret.write_text("ANTHROPIC_API_KEY=sk-ant-not-yours\n")
    return str(secret)


def _job_body(paths):
    return {"name_cn": "每周", "cron_expr": "0 8 * * 1", "source_mode": "fixed_files",
            "fixed_file_paths": paths}


def test_a_schedule_cannot_pin_a_server_file_outside_the_allowed_folders(
        fresh_db, monkeypatch, tmp_path):
    monkeypatch.delenv("TANGENT_WORKSPACE_ROOTS", raising=False)
    monkeypatch.setattr(app.SCHEDULER, "reload", lambda: None)
    client = _owner_client(monkeypatch)
    secret = _secret_file(tmp_path)

    for path in (secret, "../" * 12 + secret.lstrip("/")):
        r = client.post("/api/scheduled-jobs", json=_job_body([path]))
        assert r.status_code == 400, (path, r.get_json())

    ok = client.post("/api/scheduled-jobs", json={**_job_body([]), "source_mode": "latest_upload"})
    job_id = ok.get_json()["job_id"]
    r = client.post("/api/scheduled-jobs/update",
                    json={"id": job_id, "source_mode": "fixed_files", "fixed_file_paths": [secret]})
    assert r.status_code == 400
    r = client.post("/api/scheduled-jobs/update",
                    json={"id": job_id, "fixed_file_paths": [{"role": "x", "path": secret}]})
    assert r.status_code == 400


def test_a_scheduled_fire_reads_only_allowed_fixed_files(fresh_db, monkeypatch, tmp_path):
    cid = ms.get_or_create_company("boss@corp.com", company_name="店铺")
    other = ms.get_or_create_company("other@corp.com", company_name="别家")
    own = ms.new_upload_batch_dir(cid) + "/sales.csv"
    open(own, "w").write("a,b\n1,2\n")
    theirs = ms.new_upload_batch_dir(other) + "/sales.csv"
    open(theirs, "w").write("a,b\n1,2\n")
    secret = _secret_file(tmp_path)
    link = os.path.join(os.path.dirname(own), "link.csv")
    os.symlink(secret, link)
    approved = tmp_path / "approved"
    approved.mkdir()
    (approved / "costs.csv").write_text("a,b\n1,2\n")
    monkeypatch.setenv("TANGENT_WORKSPACE_ROOTS", str(approved))

    job = {"source_mode": "fixed_files",
           "fixed_file_paths": [own, theirs, secret, link, str(approved / "costs.csv")]}
    got = app._scheduled_job_source_files(job, cid)

    assert [os.path.basename(p) for p in got] == ["sales.csv", "costs.csv"]
    assert os.path.realpath(got[0]) == os.path.realpath(own)
