"""
test_work_queue.py — two larger pieces of work at a time per account (agent_team/work_queue.py).

  - The third waits, says so and for what, and starts by itself, in the order in which they came.
  - It holds over all processes. What a dead process left does not hold anybody up, and a waiting
    run is not taken for a dead one.
  - Other accounts and timed reports do not wait. A video waits for the server without keeping one
    of the seller's places.
  - Nobody can pile up work without end, and every request that begins some is asked.

Network-free, no real model. Run from the project root:

    .venv/bin/python -m pytest tests/test_work_queue.py -v
"""
import ast
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import (acq_videos, config, db, file_lock, metrics_store, run_repair,  # noqa: E402
                        site_owner, work_queue)
from agent_team import models as m  # noqa: E402
from agent_team.memory import SharedMemory  # noqa: E402
from tests.test_usage_records import sign_up, site  # noqa: E402, F401


@pytest.fixture
def server(site, monkeypatch):
    """A server with its owner (company 1) and one seller."""
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("SELLERS_PAY_FOR_AI", "0")
    monkeypatch.setenv("TERMS_OF_USE", "0")
    monkeypatch.setattr(work_queue, "POLL_SECONDS", 0.005)
    monkeypatch.setattr(app.limiter, "enabled", False)
    return sign_up("a@example.com"), sign_up("b@example.com")


def _company(email="b@example.com"):
    return metrics_store.get_or_create_company(email)


def _until(true, what, seconds=20):
    end = time.monotonic() + seconds
    while not true():
        assert time.monotonic() < end, f"never: {what}"
        time.sleep(0.005)


class Work:
    """Pieces of work that end when the test says so."""

    def __init__(self, monkeypatch):
        self.began, self.may_end, self.threads = [], {}, []
        monkeypatch.setattr(app, "Orchestrator", self.team)

    def team(self, memory, **_how):
        work = self

        class Team:
            def run(self):
                name = memory.goal()
                memory.set_status("running")
                work.began.append(name)
                assert work.may_end[name].wait(30), name
                memory.set_final_report(f"report {name}")
                metrics_store.finish_run(memory.snapshot()["run_id"], m.RUN_SUCCEEDED,
                                         report_path=memory.job_id)
        return Team()

    def start(self, name, email="b@example.com", timed=False):
        self.may_end[name] = threading.Event()
        company = _company(email)
        memory = SharedMemory(f"job-{name}", owner_account_id=app.CUSTOMERS.find_by_email(email)["id"],
                              store_dir=app.MEMORY_DIR, goal=name)
        memory.set_company_id(company)
        memory.set_run_id(metrics_store.create_run(company, name))
        app.JOBS[memory.job_id] = memory

        def run():
            if timed:
                with work_queue.timed():
                    app._run_team(memory, company, memory.snapshot()["run_id"])
            else:
                app._run_team(memory, company, memory.snapshot()["run_id"])
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        self.threads.append(thread)
        return memory

    def starts(self, name, email="b@example.com"):
        memory = self.start(name, email)
        _until(lambda: name in self.began, f"{name} started")
        return memory

    def waits(self, name, email="b@example.com"):
        memory = self.start(name, email)
        _until(lambda: memory.snapshot()["status"] == "waiting", f"{name} waits")
        return memory

    def end(self, *names):
        for name in names:
            self.may_end[name].set()


@pytest.fixture
def work(server, monkeypatch):
    made = Work(monkeypatch)
    yield made
    made.end(*made.may_end)
    for thread in made.threads:
        thread.join(30)
        assert not thread.is_alive()


# ---- waiting for its turn --------------------------------------------------------------------------
def test_the_third_waits_and_then_starts_by_itself(server, work):
    _owner, seller = server
    work.starts("one")
    work.starts("two")
    third = work.waits("three")
    said = seller.get(f"/api/status/{third.job_id}").get_json()
    assert said["status"] == "waiting"
    last = said["activity"][-1]["message"]
    for word in ("排队", "最多同时做 2 项", "经营报告、经营报告", "自动开始", "离开这个页面"):
        assert word in last, last
    assert not site_owner.SERVER_WORDS.search(last)
    assert [(w["title"], w["state"]) for w in seller.get("/api/work").get_json()["work"]] == [
        ("经营报告", "running"), ("经营报告", "running"), ("经营报告", "waiting")]
    rows = {r["goal_text"]: r["status"] for r in seller.get("/api/reports").get_json()["reports"]}
    assert rows == {"one": "running", "two": "running", "three": "waiting"}
    assert work.began == ["one", "two"]
    work.end("one")
    _until(lambda: "three" in work.began, "the third started")
    work.end("two", "three")
    _until(lambda: third.snapshot()["status"] == "done", "the third is done")
    messages = [a["message"] for a in third.snapshot()["activity"]]
    assert messages[-1] == "轮到这一项了，现在开始。"
    _until(lambda: not seller.get("/api/work").get_json()["work"], "nothing is left")
    # An empty lock may stay until the next work begins, which throws it away. A ticket may not.
    assert not [name for name in os.listdir(work_queue.folder(_company())) if name.endswith(".json")]


def test_they_start_in_the_order_in_which_they_came(server, work, monkeypatch):
    monkeypatch.setenv("WORK_AT_ONCE", "1")
    work.starts("one")
    for name in ("two", "three", "four"):
        work.waits(name)
    for name, following in (("one", "two"), ("two", "three"), ("three", "four")):
        work.end(name)
        _until(lambda: following in work.began, following)
    assert work.began == ["one", "two", "three", "four"]


def test_work_that_fails_gives_its_place_back(server, monkeypatch):
    monkeypatch.setenv("WORK_AT_ONCE", "1")

    def broken(*_a, **_k):
        raise RuntimeError("no")
    monkeypatch.setattr(app, "Orchestrator", broken)
    for n in range(3):
        memory = SharedMemory(f"job-{n}", store_dir=app.MEMORY_DIR, goal="x")
        app._run_team(memory, _company(), None)
        assert memory.snapshot()["status"] == "error"


def test_other_accounts_and_timed_reports_do_not_wait(server, work):
    work.starts("one")
    work.starts("two")
    work.waits("three")
    work.starts("of the owner", "a@example.com")
    timed = work.start("eight in the morning", timed=True)
    _until(lambda: "eight in the morning" in work.began, "the timed report started")
    assert timed.snapshot()["status"] == "running"
    # Nor does the seller's own work wait for it.
    assert len(work_queue.standing(_company())["work"]) == 3


def test_on_the_own_computer_nothing_waits(site, monkeypatch):
    client = sign_up("a@example.com")
    work = Work(monkeypatch)
    for name in "abcd":
        work.starts(name, "a@example.com")
    assert client.get("/api/work").get_json() == {"limit": None, "work": []}
    assert not os.path.exists(work_queue.folder(_company("a@example.com")))
    work.end(*"abcd")
    for thread in work.threads:
        thread.join(30)


# ---- processes that die, and accounts that are blocked ----------------------------------------------
CHILD = """
import sys, time
sys.path.insert(0, {root!r})
from agent_team import work_queue
work_queue.POLL_SECONDS = 0.01
with work_queue.turn({company}, "recon", job="elsewhere"):
    print("runs", flush=True)
    time.sleep(60)
"""


def test_it_holds_over_processes_and_a_dead_one_frees_its_place(server, work, monkeypatch):
    monkeypatch.setenv("WORK_AT_ONCE", "1")
    env = {**os.environ, "SKIP_DOTENV": "1", "FLASK_SKIP_DOTENV": "1"}
    child = subprocess.Popen([sys.executable, "-c", CHILD.format(root=ROOT, company=_company())],
                             env=env, stdout=subprocess.PIPE, text=True)
    try:
        assert child.stdout.readline().strip() == "runs"
        memory = work.waits("two")
        assert "对账" in memory.snapshot()["activity"][-1]["message"]
        time.sleep(0.1)
        assert work.began == []
    finally:
        child.kill()
        child.wait()
        child.stdout.close()
    _until(lambda: work.began == ["two"], "it started")


def test_a_waiting_run_is_not_taken_for_a_dead_one(server, work, monkeypatch):
    monkeypatch.setattr(work_queue, "ALIVE_SECONDS", 0.05)
    work.starts("one")
    work.starts("two")
    waiting = work.waits("three")
    run_id, state = waiting.snapshot()["run_id"], waiting._path()
    old = time.time() - 2 * 3600
    with db.session_scope() as s:
        for run in s.query(m.Run):
            run.started_at = datetime.utcnow() - timedelta(hours=2)
    os.utime(state, (old, old))
    _until(lambda: os.path.getmtime(state) > old + 60, "it said that it is still there")
    for name in ("one", "two"):
        os.utime(os.path.join(app.MEMORY_DIR, f"job-{name}.json"))
    assert run_repair.repair() == []
    assert metrics_store.get_run(run_id)["status"] == "running"


def test_a_run_whose_process_died_while_it_waited_is_ended(server):
    _owner, seller = server
    memory = SharedMemory("job-lost", owner_account_id=app.CUSTOMERS.find_by_email("b@example.com")["id"],
                          store_dir=app.MEMORY_DIR, goal="lost")
    memory.set_company_id(_company())
    memory.set_run_id(run_id := metrics_store.create_run(_company(), "lost"))
    memory.set_status("waiting")
    home = work_queue.folder(_company())
    os.makedirs(home)
    with open(os.path.join(home, f"{1:020d}-dead.json"), "w", encoding="utf-8") as f:
        json.dump({"kind": "report", "job": "job-lost", "state": "waiting", "held": False,
                   "waited": True, "since": "2026-06-01T00:00:00Z"}, f)
    assert seller.get("/api/work").get_json()["work"] == []
    old = time.time() - 2 * 3600
    os.utime(memory._path(), (old, old))
    with db.session_scope() as s:
        s.get(m.Run, run_id).started_at = datetime.utcnow() - timedelta(hours=2)
    assert run_repair.repair() == [run_id]
    assert "请重新开始" in SharedMemory.load("job-lost", app.MEMORY_DIR).snapshot()["error"]


def test_work_of_a_blocked_account_does_not_start_later(server, work):
    owner, _seller = server
    account = app.CUSTOMERS.find_by_email("b@example.com")["id"]
    work.starts("one")
    work.starts("two")
    third = work.waits("three")
    assert owner.post(f"/api/owner/accounts/{account}/blocked", json={"blocked": True}).status_code == 200
    work.end("one")
    _until(lambda: third.snapshot()["status"] == "error", "the third was given up")
    assert third.snapshot()["error"] == work_queue.BLOCKED and "three" not in work.began
    assert metrics_store.get_run(third.snapshot()["run_id"])["status"] == "failed"


def test_an_account_with_waiting_work_is_not_deleted(server, work, monkeypatch):
    _owner, seller = server
    company = _company()
    with work_queue.turn(company, "import", job="x"):
        answer = seller.post("/api/account/delete", json={"password": "password1"})
        assert answer.status_code == 409 and "还有工作在进行" in answer.get_json()["error"]
    assert seller.post("/api/account/delete", json={"password": "password1"}).get_json() == {
        "ok": True, "left": 0}
    assert not os.path.exists(work_queue.folder(company))


def test_a_broken_disk_stops_no_work(server, monkeypatch):
    def full(*_a):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(work_queue, "_put", full)
    ran = []
    for _ in range(3):
        with work_queue.turn(_company(), "report"):
            ran.append(1)
    assert len(ran) == 3
    with pytest.raises(OSError, match="of the work"):           # a fault of the work itself is not hidden
        with work_queue.turn(_company(), "report"):
            raise OSError("of the work")


# ---- a history import ---------------------------------------------------------------------------------
def test_an_import_waits_too_and_its_page_says_so(server, work, monkeypatch):
    _owner, seller = server
    done = []
    monkeypatch.setattr(app, "_import_files", lambda job, *_a, **_k: (
        done.append(job["job_id"]), job.update(status="done")))
    work.starts("one")
    work.starts("two")
    account = app.CUSTOMERS.find_by_email("b@example.com")["id"]
    job = {"job_id": "0123456789ab", "company_id": _company(), "customer_id": account,
           "status": "running", "total": 1, "done": 0, "cost": 0.0, "_inputs": [("a.csv", "x")],
           "_onboarding": False, "files": [{"name": "a.csv", "status": "pending", "metrics": 0}]}
    app._start_import(job, app._import_job_lock(job["job_id"]), account, job["_inputs"])
    url = f"/api/company-brain/import/{job['job_id']}"
    _until(lambda: seller.get(url).get_json()["status"] == "waiting", "it waits")
    page = seller.get(url).get_json()
    assert "排队" in page["waits"] and page["files"][0]["status"] == "pending" and not page["can_retry"]
    # The same from another web process, which knows only the record.
    app.IMPORT_JOBS.clear()
    assert seller.get(url).get_json()["status"] == "waiting"
    assert seller.post(f"{url}/retry").status_code == 409
    app.IMPORT_JOBS[job["job_id"]] = job
    work.end("one")
    _until(lambda: done == [job["job_id"]], "it started")
    assert "waits" not in seller.get(url).get_json()


def test_an_import_whose_process_died_while_it_waited_can_be_repeated(server):
    _owner, seller = server
    account = app.CUSTOMERS.find_by_email("b@example.com")["id"]
    app._persist_import_job({
        "job_id": "ba9876543210", "company_id": _company(), "customer_id": account, "status": "waiting",
        "waits": "x", "total": 1, "done": 0, "cost": 0.0, "_inputs": [("a.csv", "x")],
        "_onboarding": False, "files": [{"name": "a.csv", "status": "pending", "metrics": 0}]})
    page = seller.get("/api/company-brain/import/ba9876543210").get_json()
    assert page["status"] == "interrupted" and page["can_retry"]


# ---- a video ------------------------------------------------------------------------------------------
@pytest.fixture
def video(server, monkeypatch):
    """A product with a claimed video. Returns what `make` needs, and what the page would say."""
    company, made = _company(), []
    who = {"company_id": company, "platform": "amazon", "product_id": "B0ABCD1234", "store": "shopify"}
    acq_videos._change(company, "amazon", "B0ABCD1234", lambda c: c["videos"].update(
        shopify={"job": "token", "error": "", "since": datetime.utcnow().isoformat()}))

    def render(*_a):
        made.append(work_queue.standing(company)["work"])
        raise acq_videos.ProductError("stop here")
    monkeypatch.setattr(acq_videos, "_render", render)

    def stands():
        content = acq_videos._load(company, "amazon", "B0ABCD1234")
        return acq_videos._state(content["videos"].get("shopify") or {}, "", 20)
    return {**who, "token": "token"}, stands, made


def test_a_video_waits_for_the_seller_s_own_work(server, work, video):
    job, stands, made = video
    work.starts("one")
    work.starts("two")
    thread = threading.Thread(target=acq_videos.make, kwargs=job, daemon=True)
    thread.start()
    _until(lambda: "最多同时做" in stands().get("waits", ""), "the video waits")
    assert stands()["state"] == "making" and not made
    # It keeps no place of the server's: the video of somebody else can be made meanwhile.
    file_lock.take(file_lock.path("videos")).close()
    work.end("one")
    thread.join(20)
    assert [w["kind"] for w in made[0]] == ["report", "video"]
    assert stands() == {"state": "none", "error": "stop here"}


def test_a_video_that_waits_for_the_server_keeps_no_place(server, work, video, monkeypatch):
    monkeypatch.setenv("WORK_AT_ONCE", "1")
    job, stands, made = video
    other = file_lock.take(file_lock.path("videos"))            # somebody else's video
    thread = threading.Thread(target=acq_videos.make, kwargs=job, daemon=True)
    thread.start()
    _until(lambda: stands().get("waits") == work_queue.SERVER_BUSY, "the video waits")
    work.starts("one")                                          # which came later
    other.close()
    _until(lambda: "最多同时做" in stands().get("waits", ""), "now it waits for the report")
    work.end("one")
    thread.join(20)
    assert len(made) == 1


def test_a_video_that_waits_long_is_not_begun_twice(server, work, video, monkeypatch):
    monkeypatch.setattr(work_queue, "ALIVE_SECONDS", 0.02)
    job, stands, made = video
    work.starts("one")
    work.starts("two")
    thread = threading.Thread(target=acq_videos.make, kwargs=job, daemon=True)
    thread.start()
    _until(lambda: stands().get("waits"), "the video waits")
    long_ago = (datetime.utcnow() - timedelta(hours=1)).isoformat()
    acq_videos._change(*[job[k] for k in ("company_id", "platform", "product_id")],
                       lambda c: c["videos"]["shopify"].update(since=long_ago))
    _until(lambda: stands()["state"] == "making", "it says that it is still there")
    # Deleted while it waits: it goes away by itself, and leaves nothing.
    acq_videos._change(*[job[k] for k in ("company_id", "platform", "product_id")],
                       lambda c: c["videos"].clear())
    thread.join(20)
    assert not thread.is_alive() and not made


# ---- not without end -------------------------------------------------------------------------------------
def test_when_enough_waits_nothing_more_is_begun(server, work, monkeypatch):
    monkeypatch.setenv("WORK_WAITING", "2")
    _owner, seller = server
    for name in ("one", "two"):
        work.starts(name)
    for name in ("three", "four"):
        work.waits(name)
    monkeypatch.setattr(app.threading, "Thread", lambda *_a, **_k: pytest.fail("it was begun"))
    before = metrics_store.list_runs(_company())
    for path in ("/api/run", "/api/recon/run", "/api/ar/run", "/api/cash/run", "/api/market-intel/run",
                 "/api/crossborder/threeflow/run", "/api/onboarding/generate",
                 "/api/fusion/conversations/1/handoff", "/api/company-brain/import",
                 "/api/company-brain/import/0123456789ab/retry",
                 "/api/studio/videos/amazon/B0ABCD1234/make"):
        answer = seller.post(path, json={})
        said = answer.get_json()
        assert (answer.status_code, said["code"]) == (409, "work_full"), path
        assert "2 项工作在排队" in said["error"] and "自动开始" in said["error"]
        assert not site_owner.SERVER_WORDS.search(said["error"])
    assert metrics_store.list_runs(_company()) == before


def test_every_request_that_begins_larger_work_is_asked():
    """A new one has to be entered in app._STARTS_WORK."""
    with open(app.__file__.replace(".pyc", ".py"), encoding="utf-8") as f:
        tree = ast.parse(f.read())
    starters = {"_run_team", "_run_wizard_team", "_run_recon", "_run_ar", "_run_crossborder",
                "_run_cash_position", "_run_market_intel_for_company", "_start_import", "_run_for"}
    routes = {rule.endpoint for rule in app.app.url_map.iter_rules()}
    found = set()
    for function in (n for n in tree.body if isinstance(n, ast.FunctionDef)):
        names = {n.id for n in ast.walk(function) if isinstance(n, ast.Name)}
        videos = any(isinstance(n, ast.Attribute) and n.attr == "make"
                     and getattr(n.value, "id", "") == "acq_videos" for n in ast.walk(function))
        if function.name in routes and (names & starters or videos):
            found.add(function.name)
    assert found == app._STARTS_WORK


def test_every_kind_of_work_has_a_name_and_a_page(server):
    with open(os.path.join(ROOT, "app.py"), encoding="utf-8") as f:
        source = f.read()
    used = {"report", "import", "video"}
    used |= {kind for kind in work_queue.KINDS if f'), "{kind}")' in source}
    assert used == set(work_queue.KINDS)
    for _title, page in work_queue.KINDS.values():
        assert server[1].get(page).status_code == 200, page


# ---- timed reports --------------------------------------------------------------------------------------
def test_so_many_timed_reports_may_be_switched_on(server, monkeypatch):
    monkeypatch.setenv("SCHEDULES_PER_ACCOUNT", "2")
    _owner, seller = server
    new = {"name_cn": "周报", "cron_expr": "0 8 * * mon", "delivery_channels": ["email"]}

    def make(**more):
        return seller.post("/api/scheduled-jobs", json={**new, **more})
    first, _second = make().get_json()["job_id"], make().get_json()["job_id"]
    refused = make()
    assert (refused.status_code, refused.get_json()["code"]) == (409, "schedules_full")
    assert "最多同时开启 2 个" in refused.get_json()["error"]
    assert seller.post("/api/onboarding/schedule", json={"channels": ["email"]}).status_code == 409
    # The morning summary takes seconds and does not count; one that is off does not either.
    assert seller.post("/api/today/digest", json={"enabled": True, "time": "08:30",
                                                  "channels": ["email"]}).status_code == 200
    off = make(active=False).get_json()["job_id"]
    change = "/api/scheduled-jobs/update"
    assert seller.post(change, json={"id": off, "active": True}).status_code == 409
    assert seller.post(change, json={"id": first, "active": True, "name_cn": "x"}).status_code == 200
    assert seller.post(change, json={"id": first, "active": False}).status_code == 200
    assert seller.post(change, json={"id": off, "active": True}).status_code == 200


@pytest.mark.parametrize("env, expected", [("", (None, None)), ("production", (2, 5))],
                         ids=["own computer", "server"])
def test_what_blank_settings_mean(monkeypatch, env, expected):
    monkeypatch.setenv("APP_ENV", env)
    for name in ("WORK_AT_ONCE", "SCHEDULES_PER_ACCOUNT"):
        monkeypatch.delenv(name, raising=False)
    assert (config.work_at_once(), config.schedules_per_account()) == expected
    for name in ("WORK_AT_ONCE", "SCHEDULES_PER_ACCOUNT"):
        monkeypatch.setenv(name, "0")
    assert (config.work_at_once(), config.schedules_per_account()) == (None, None)


# ---- the page ---------------------------------------------------------------------------------------
def test_the_page_hears_of_work_that_was_started_and_of_files_that_were_sent(tmp_path):
    """work.js and storage.js look again when these arrive, also when the seller stays on the page."""
    js = os.path.join(ROOT, "frontend", "js")
    with open(os.path.join(js, "api.js"), encoding="utf-8") as fh:
        script = fh.read()
    for name, events in (("work.js", ("refused", "started")), ("storage.js", ("refused", "uploaded")),
                         ("terms.js", ("refused",))):
        with open(os.path.join(js, name), encoding="utf-8") as fh:
            source = fh.read()
        assert all(f'window.addEventListener("{event}"' in source for event in events), name
    if not shutil.which("node"):
        return
    (tmp_path / "api.mjs").write_text(script, encoding="utf-8")
    (tmp_path / "check.mjs").write_text("""
import assert from "node:assert/strict";
globalThis.CustomEvent = class { constructor(type, { detail } = {}) { Object.assign(this, { type, detail }); } };
const told = [];
globalThis.dispatchEvent = (e) => told.push([e.type, e.detail]);
const answer = (status, data) => { globalThis.fetch = async () => ({ ok: status < 400, status, json: async () => data }); };
const api = await import("./api.mjs");
answer(200, { job_id: "j1" }); await api.startCash();
answer(200, { job_id: "j1", status: "running" }); await api.getWork();
answer(200, { files: [] }); await api.modifyUploads(new FormData());
answer(409, { error: "x", code: "work_full" }); await assert.rejects(api.startCash());
assert.deepEqual(told, [["started", "j1"], ["uploaded", undefined], ["refused", "work_full"]]);
""", encoding="utf-8")
    done = subprocess.run(["node", str(tmp_path / "check.mjs")], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr[-2000:]
