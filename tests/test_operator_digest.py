"""
test_operator_digest.py — daily operator, step 4: the Docker scheduler worker and 今日晨报.

  - the worker (root scheduler.py) registers every built-in job the web app does, keeps
    them across its once-a-minute reload, and runs each under its Postgres lock;
  - the setting: off by default, one job per account, checked input, pause, and safe to
    edit through the ordinary 定时任务 routes;
  - one fire: the page's facts in the seller's channels, no run and no model, never twice
    for one occurrence, nothing on a quiet morning, and a failed morning's changes carried
    into the next digest;
  - the text: counts per source and never a total, nothing from an uploaded file can add a
    link, mention or line, and 企业微信's size limit holds.

Hermetic: hand-built engine results, fake senders, no network, no model calls.

    .venv/bin/python -m pytest tests/test_operator_digest.py -v
"""
import os
import sys
from datetime import date, datetime, timedelta

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
import scheduler as worker  # noqa: E402
from agent_team import (db, delivery, metrics_store as ms, operator_digest,  # noqa: E402
                        operator_items, operator_today)
from agent_team.customers import CustomerStore  # noqa: E402
from agent_team.models import RUN_KIND_RECON, OperatorItemEvent, Run  # noqa: E402
from agent_team.scheduler import ReportScheduler  # noqa: E402

D0 = date.today() - timedelta(days=3)
A, B = "a@corp.com", "b@corp.com"
WEBHOOK = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=test"


@pytest.fixture
def fresh_db(tmp_path, monkeypatch):
    db.init_db(str(tmp_path / "brain.db"))
    store = CustomerStore()       # one account; the isolation test adds a second
    store.create_account(name="a", email=A, password="password1")
    monkeypatch.setattr(app, "CUSTOMERS", store)
    yield store


@pytest.fixture
def outbox(monkeypatch):
    """Both transports, replaced by a list. outbox.fail = {channel: error} makes one fail."""
    class Outbox(list):
        fail = {}

    box = Outbox()

    def _send(channel, to, body, subject=None):
        box.append({"channel": channel, "to": to, "body": body, "subject": subject})
        err = box.fail.get(channel)
        return (False, err) if err else (True, None)

    monkeypatch.setattr(delivery, "send_email",
                        lambda to, subject, body, **kw: _send("email", to, body, subject))
    monkeypatch.setattr(delivery, "send_wechat_webhook",
                        lambda url, markdown, **kw: _send("wechat", url, markdown))
    return box


def _login(store, email=A):
    client = app.app.test_client()
    with client.session_transaction() as sess:
        sess["customer_id"] = store.find_by_email(email)["id"]
    return client


def _cid(email=A):
    return ms.get_or_create_company(email, company_name="甲公司")


def _run(cid, refs, *, kind="threeflow", now=None):
    """Save and ingest one 跨境 run. refs = [(ref, amount[, currency[, cause]])]."""
    exceptions = []
    for r in refs:
        ref, amount, currency, cause = (*r, None, None)[:4]
        exceptions.append({"ref": ref, "cause": cause or "缺流", "severity": "高",
                           "amount": amount, "currency": currency or "CNY",
                           "event_date": (D0 - timedelta(days=2)).isoformat()})
    run_id = ms.create_run(cid, kind, kind=RUN_KIND_RECON)
    result = {"exceptions": exceptions, "coverage": {"kind": "range", "as_of": None, "files": [
        {"role": "orders", "file": "o.csv", "date_from": (D0 - timedelta(days=29)).isoformat(),
         "date_to": D0.isoformat(), "row_count": 10, "dated_rows": 10, "digest": f"d{run_id}"}]}}
    ms.save_crossborder_report(cid, run_id, kind, result)
    operator_items.save_upload_coverage(cid, run_id, kind, result["coverage"])
    operator_items.ingest_run(cid, run_id, kind, result, now=now)
    return run_id


def _turn_on(cid, channels=("email",), time="08:30"):
    return operator_digest.save_job(cid, enabled=True, time=time, channels=channels)


def _fire(cid, occurrence="2026-12-22T08:30:00+08:00"):
    job = ms.get_scheduled_job(operator_digest.get_job(cid)["id"])
    return app._execute_scheduled_job(dict(job, occurrence=occurrence))


def _compose(cid, **kw):
    return operator_digest.compose(operator_today.build(cid), company_name="甲公司",
                                   url="http://x/today", **kw)


# ---------------------------------------------------------------------------
# The Docker worker runs the built-in jobs
# ---------------------------------------------------------------------------
def test_the_worker_registers_every_built_in_job_and_keeps_them_on_reload(fresh_db):
    built_in = {f"sys-{name}" for name in app.SCHEDULER._system_jobs}
    assert {"sys-market-intel-daily", "sys-cash-position-cadence"} <= built_in
    job_id = _turn_on(_cid())["id"]
    sched = worker.build_scheduler()
    sched.start()
    try:
        want = built_in | {"sys-fusion-attachments-prune-nightly", f"job-{job_id}"}
        assert set(sched.job_ids()) == want
        sched.reload()
        assert set(sched.job_ids()) == want
    finally:
        sched.shutdown()


class _FakePostgres:
    """Just enough of an engine for the advisory lock: grants it, or says it is held."""

    def __init__(self, grant):
        self.grant, self.calls, self.closed = grant, [], 0

    def connect(self):
        return self

    def execute(self, statement, params):
        self.calls.append((str(statement), params["k"]))
        return self

    def scalar(self):
        return self.grant

    def commit(self):
        pass

    def close(self):
        self.closed += 1


@pytest.mark.parametrize("grant", [True, False])
def test_each_worker_job_runs_only_under_its_own_lock(monkeypatch, grant):
    engine = _FakePostgres(grant)
    monkeypatch.setattr(worker, "_is_postgres", lambda: True)
    monkeypatch.setattr(worker.db, "engine", engine)
    ran = []
    worker._locked_system_job("cash-position-cadence", lambda: ran.append("cash"))()
    worker._make_locked_executor(lambda job: ran.append(job["id"]))({"id": 7})
    assert ran == (["cash", 7] if grant else [])
    cash = worker._advisory_key("system_job:cash-position-cadence")
    # The saved jobs' lock name must not change: an old and a new worker overlap in a deploy.
    seven = worker._advisory_key("scheduled_job:7")
    assert cash != seven
    keys = [k for _, k in engine.calls]
    assert keys == ([cash, cash, seven, seven] if grant else [cash, seven])
    assert engine.closed == 2


def test_a_failing_job_still_releases_its_lock(monkeypatch):
    engine = _FakePostgres(True)
    monkeypatch.setattr(worker, "_is_postgres", lambda: True)
    monkeypatch.setattr(worker.db, "engine", engine)

    def boom():
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        worker._locked_system_job("x", boom)()
    assert "pg_advisory_unlock" in engine.calls[-1][0] and engine.closed == 1


# ---------------------------------------------------------------------------
# The setting
# ---------------------------------------------------------------------------
def test_the_digest_is_off_until_the_seller_turns_it_on(fresh_db):
    assert app.app.test_client().get("/api/today/digest").status_code == 401
    assert app.app.test_client().post("/api/today/digest", json={}).status_code == 401
    client = _login(fresh_db)
    d = client.get("/api/today/digest").get_json()
    assert d["enabled"] is False and d["time"] == "08:30" and d["channels"] == ["email"]
    assert d["email"] == A and d["email_ready"] is False and d["wechat_ready"] is False
    # Saving it as off creates nothing.
    r = client.post("/api/today/digest", json={"enabled": False, "time": "08:30", "channels": []})
    assert r.status_code == 200 and ms.list_scheduled_jobs(_cid()) == []


def test_one_job_per_account_is_created_changed_and_paused(fresh_db):
    client = _login(fresh_db)
    r = client.post("/api/today/digest",
                    json={"enabled": True, "time": "07:05", "channels": ["email", "email", "fax"]})
    d = r.get_json()
    assert r.status_code == 200 and d["enabled"] is True and d["time"] == "07:05"
    assert d["channels"] == ["email"] and "T07:05:00+08:00" in d["next_run_at"]
    client.post("/api/today/digest", json={"enabled": True, "time": "09:30", "channels": ["email"]})
    d = client.post("/api/today/digest",
                    json={"enabled": False, "time": "09:30", "channels": ["email"]}).get_json()
    assert d["enabled"] is False and d["time"] == "09:30" and d["next_run_at"] is None
    jobs = ms.list_scheduled_jobs(_cid())
    assert [(j["engine_kind"], j["cron_expr"], j["active"]) for j in jobs] == [
        ("today_digest", "30 9 * * *", False)]


@pytest.mark.parametrize("body", [
    {}, {"enabled": "yes", "time": "08:30", "channels": ["email"]},
    {"enabled": True, "time": "8:30", "channels": ["email"]},
    {"enabled": True, "time": "24:00", "channels": ["email"]},
    {"enabled": True, "time": None, "channels": ["email"]},
    {"enabled": True, "time": "08:30", "channels": []},
    {"enabled": True, "time": "08:30", "channels": [5, "service_account"]},
    {"enabled": True, "time": "08:30", "channels": ["wechat"]},       # no group robot saved
])
def test_a_bad_setting_is_refused_and_nothing_is_saved(fresh_db, body):
    r = _login(fresh_db).post("/api/today/digest", json=body)
    assert r.status_code == 400 and r.get_json()["error"]
    assert ms.list_scheduled_jobs(_cid()) == []


def test_the_schedule_routes_never_turn_a_digest_into_a_report_run(fresh_db):
    """A report run costs model money, so a digest must stay one when its row is edited."""
    client = _login(fresh_db)
    job = _turn_on(_cid())
    r = client.post("/api/scheduled-jobs/update",
                    json={"id": job["id"], "active": False, "engine_kind": job["engine_kind"]})
    assert r.status_code == 200
    saved = operator_digest.get_job(_cid())
    assert saved["id"] == job["id"] and saved["active"] is False
    assert client.post("/api/scheduled-jobs/delete", json={"id": job["id"]}).status_code == 200
    assert client.get("/api/today/digest").get_json()["enabled"] is False


# ---------------------------------------------------------------------------
# One fire
# ---------------------------------------------------------------------------
def test_a_fire_sends_the_pages_facts_and_starts_no_run(fresh_db, outbox, monkeypatch):
    monkeypatch.setenv("APP_BASE_URL", "https://shop.example")
    monkeypatch.setattr(app, "Orchestrator", None)        # any report run would crash
    cid = _cid()
    ms.merge_profile(cid, {"wechat_webhook": WEBHOOK})
    _run(cid, [("T1", 9000), ("T2", 100, "USD")])
    _turn_on(cid, ("email", "wechat"))
    with db.session_scope() as s:
        runs = s.query(Run).count()
    out = _fire(cid)
    assert out["status"] == "succeeded" and out["run_id"] is None
    with db.session_scope() as s:
        assert s.query(Run).count() == runs
    email, wechat = outbox
    assert email["to"] == A and wechat["to"] == WEBHOOK
    assert email["subject"] == f"甲公司 · 今日晨报 {operator_items.business_today()}"
    for message in (email, wechat):
        assert "1. 三流合一 ¥9,000.00 · 缺流 · 参考号 T1" in message["body"]
        assert "2. 三流合一 USD 100.00" in message["body"]
        assert "新出现：三流合一 2 项" in message["body"]
        assert "https://shop.example/today" in message["body"]
    d = _login(fresh_db).get("/api/today/digest").get_json()
    assert {x["channel"]: x["status"] for x in d["last_deliveries"]} == {
        "email": "sent", "wechat": "sent"}
    assert d["nothing_last_run"] is False


def test_one_occurrence_is_never_sent_twice(fresh_db, outbox):
    cid = _cid()
    _run(cid, [("T1", 900)])
    _turn_on(cid)
    assert _fire(cid)["status"] == _fire(cid)["status"] == "succeeded"
    assert len(outbox) == 1
    _fire(cid, "2026-12-23T08:30:00+08:00")
    assert len(outbox) == 2


def test_the_schedulers_own_fire_reaches_the_seller(fresh_db, outbox):
    """Through ReportScheduler._fire, whose swallowed errors would hide a broken path."""
    cid = _cid()
    _run(cid, [("T1", 900)])
    ReportScheduler(app._execute_scheduled_job)._fire(_turn_on(cid)["id"])
    assert len(outbox) == 1 and operator_digest.get_job(cid)["last_status"] == "succeeded"


def test_a_quiet_morning_sends_nothing(fresh_db, outbox):
    cid = _cid()
    _turn_on(cid)
    out = _fire(cid)
    assert out["status"] == "skipped_nothing_new" and out["ran"] is False
    _run(cid, [("T1", 900)], now=datetime.utcnow() - timedelta(days=40))
    operator_items.decide(cid, operator_items.list_items(cid)[0]["id"], "已核实")
    assert _fire(cid)["status"] == "skipped_nothing_new"
    assert outbox == [] and ms.list_deliveries(company_id=cid) == []
    assert _login(fresh_db).get("/api/today/digest").get_json()["nothing_last_run"] is True


def test_changes_are_reported_once_and_a_failed_morning_carries_them_over(fresh_db, outbox):
    cid = _cid()
    _run(cid, [("T1", 900)])
    _turn_on(cid)
    outbox.fail = {"email": "SMTP 未配置"}
    assert _fire(cid, "day-1")["status"] == "failed"
    outbox.fail = {}
    assert _fire(cid, "day-2")["status"] == "succeeded"
    assert "新出现：三流合一 1 项" in outbox[1]["body"]
    # The seller has now been told; date the event before that digest to pass the clock's
    # one-second precision.
    with db.session_scope() as s:
        for e in s.query(OperatorItemEvent).all():
            e.at = datetime.utcnow() - timedelta(hours=1)
    assert _fire(cid, "day-3")["status"] == "succeeded"
    assert "新出现" not in outbox[2]["body"] and "1. 三流合一 ¥900.00" in outbox[2]["body"]


def test_an_error_while_building_is_recorded_not_raised(fresh_db, outbox, monkeypatch):
    cid = _cid()
    _turn_on(cid)
    monkeypatch.setattr(operator_today, "build", lambda *a, **k: 1 / 0)
    assert _fire(cid)["status"] == "failed"
    assert outbox == [] and operator_digest.get_job(cid)["last_status"] == "failed"


def test_another_companys_items_are_never_in_a_digest(fresh_db, outbox):
    _run(_cid(A), [("SECRET-A", 90000)])
    fresh_db.create_account(name="b", email=B, password="password1")
    _run(_cid(B), [("OWN-B", 10)])
    _turn_on(_cid(B))
    _fire(_cid(B))
    assert [m["to"] for m in outbox] == [B]
    assert "OWN-B" in outbox[0]["body"] and "SECRET-A" not in outbox[0]["body"]


# ---------------------------------------------------------------------------
# The text
# ---------------------------------------------------------------------------
def test_counts_are_per_source_and_no_amount_is_totalled(fresh_db):
    cid = _cid()
    _run(cid, [(f"T{i}", 1000 * i) for i in range(1, 7)])
    _run(cid, [("R1", 70), ("R2", 80)], kind="rebate")
    text = _compose(cid)["text"]
    assert "新出现：三流合一 6 项、退税 2 项" in text
    assert "【其他待处理】\n三流合一 1 项、退税 2 项" in text
    assert "8 项" not in text and "21,000" not in text and "21,150" not in text


def test_the_cash_crunch_leads_and_is_enough_to_send():
    data = {"today": "2026-12-22", "act_on": [], "since_last": [], "everything_else": [],
            "needs_look": {"held": [], "out_of_window": []}, "sources": [],
            "cash": {"available_now": 120000.0, "as_of": "2026-12-20", "stale": True,
                     "crunch_date": "2026-12-29", "shortfall": 35000.0}}
    assert operator_digest.worth_sending(data)
    text = operator_digest.compose(data, company_name="甲公司", url="u")["text"]
    assert "【现金】\n可动用 ¥120,000.00（数据截至 2026-12-20），数据较旧\n" in text
    assert "最早现金紧张：2026-12-29，缺口 ¥35,000.00" in text
    data["cash"].update(crunch_date=None, shortfall=None)
    assert not operator_digest.worth_sending(data)


def test_text_from_a_file_cannot_add_links_mentions_or_lines(fresh_db):
    cid = _cid()
    _run(cid, [("A1](http://evil.example)[x", 10, None, "缺流\n\n**假** <@all> `x`")])
    message = _compose(cid)
    line = next(ln for ln in message["markdown"].split("\n") if ln.startswith("1. "))
    assert not set("[]<>*`") & set(line) and "假" in line
    assert message["markdown"].count("](") == 1          # only our own link to /today
    subject = operator_digest.compose(operator_today.build(cid), company_name="甲\r\nBcc: x",
                                      url="u")["subject"]
    assert "\n" not in subject and "\r" not in subject


def test_a_long_digest_fits_wechats_limit_and_keeps_its_link(fresh_db):
    cid = _cid()
    _run(cid, [(f"{i}" + "参" * 60, 1000 + i, None, "因" * 60) for i in range(5)])
    data = operator_today.build(cid)
    data["needs_look"]["held"] = [
        {"source_label": "三流合一", "items": [1], "run_id": i} for i in range(80)]
    markdown = operator_digest.compose(data, company_name="甲" * 300,
                                       url="https://shop.example/today")["markdown"]
    assert len(markdown.encode("utf-8")) <= operator_digest.WECHAT_MAX_BYTES
    assert markdown.startswith("### 甲") and markdown.endswith("(https://shop.example/today)")
    assert "\n5. " in markdown
