"""
test_run_repair.py — work that a restart cut off does not stay "running" for ever (run_repair.py).

  - It ends an hour after its last sign of life: its row and its stored state together, so that the
    page stops waiting, says why and offers a new start.
  - Living work is never touched: neither a long run that still writes, nor one that another process
    does, nor one that is only slow and finishes after all.
  - What a run marked "running" was blocking is free again: the watched folder, the end of an
    account.
  - A run that breaks before it could say so ends at once.

Network-free, no real model. Run from the project root:

    .venv/bin/python -m pytest tests/test_run_repair.py -v
"""
import json
import os
import sys
import threading
from datetime import datetime, timedelta

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import config, db, file_pickup, metrics_store as ms, run_repair  # noqa: E402
from agent_team.memory import SharedMemory  # noqa: E402
from agent_team.models import (RUN_FAILED, RUN_KIND_ACQ_DRAFT, RUN_KIND_IMPORT,  # noqa: E402
                               RUN_KIND_REPORT, RUN_RUNNING, RUN_SUCCEEDED, Run)
from tests.test_access import OWNER, SELLER, ask, company_of, owner, seller  # noqa: E402,F401
from tests.test_usage_records import names, site  # noqa: E402,F401


def start(kind=RUN_KIND_REPORT, minutes=90, silent=None, job="job1", email=SELLER, path=None):
    """A run that began `minutes` ago and gave its last sign of life `silent` minutes ago (None: it
    keeps no state). Returns its id."""
    now = datetime.utcnow()
    run_id = ms.create_run(company_of(email), "goal", kind=kind)
    with db.session_scope() as s:
        s.query(Run).filter_by(id=run_id).update(
            {"started_at": now - timedelta(minutes=minutes), "report_path": path})
    if silent is not None:
        memory = SharedMemory(job, os.environ["MEMORY_DIR"])
        memory.set_run_id(run_id)
        memory.set_company_id(company_of(email))
        memory.set_status("running")
        rest(job, silent)
    return run_id


def rest(job, minutes):
    path = state_path(job)
    at = datetime.now().timestamp() - minutes * 60
    os.utime(path, (at, at))


def state_path(job):
    return os.path.join(os.environ["MEMORY_DIR"], f"{job}.json")


def row(run_id):
    return ms.get_run(run_id)


def state(job="job1"):
    with open(state_path(job), encoding="utf-8") as fh:
        return json.load(fh)


# ---- cut off ------------------------------------------------------------------------------------
def test_the_page_stops_waiting_and_offers_a_new_start(seller):
    run_id = start(silent=61)
    assert ask(seller, "GET", "/api/status/job1")["status"] == "running"
    assert run_repair.repair() == [run_id]

    assert row(run_id)["status"] == RUN_FAILED and row(run_id)["finished_at"]
    snap = ask(seller, "GET", "/api/status/job1")
    assert (snap["status"], snap["error"]) == ("error", run_repair.INTERRUPTED)
    report = ask(seller, "GET", f"/api/reports/{run_id}")
    assert (report["status"], report["error"]) == ("failed", run_repair.INTERRUPTED)
    assert run_repair.was_cut(row(run_id)["report_path"], state())
    assert names(company_id=company_of(SELLER), kind="run") == ["report"]      # as failed, once
    assert run_repair.repair() == []


def test_a_draft_without_a_stored_state_counts_from_its_start(seller):
    old, new = start(RUN_KIND_ACQ_DRAFT, 61), start(RUN_KIND_ACQ_DRAFT, 59)
    assert run_repair.repair() == [old]
    assert row(old)["status"] == RUN_FAILED and run_repair.was_cut(row(old)["report_path"], None)
    assert row(new)["status"] == RUN_RUNNING


def test_finished_work_whose_row_was_never_written_counts_as_done(seller):
    run_id = start(silent=61)
    memory = SharedMemory.load("job1", os.environ["MEMORY_DIR"])
    memory.set_final_report("# 报告")
    memory.set_status("done")
    rest("job1", 61)
    assert run_repair.repair() == [run_id]
    assert (row(run_id)["status"], row(run_id)["report_path"]) == (RUN_SUCCEEDED, "job1")
    assert state()["status"] == "done"
    assert ask(seller, "GET", f"/api/reports/{run_id}").get("error") is None


def test_the_hour_can_be_set(seller, monkeypatch):
    run_id = start(silent=20, minutes=30)
    assert run_repair.repair() == []
    monkeypatch.setenv("RUN_SILENT_MINUTES", "15")
    assert run_repair.repair() == [run_id]
    for wrong in ("0", "-5", "abc", ""):
        monkeypatch.setenv("RUN_SILENT_MINUTES", wrong)
        assert config.run_silent_minutes() == 60


# ---- living work ----------------------------------------------------------------------------------
def test_a_long_run_that_still_writes_is_left_alone(seller):
    run_id = start(minutes=600, silent=59)
    assert run_repair.repair() == []
    assert row(run_id)["status"] == RUN_RUNNING and state()["status"] == "running"


def test_an_import_lives_as_long_as_its_own_record(seller):
    run_id = start(RUN_KIND_IMPORT, minutes=300)
    folder = os.path.join(os.environ["UPLOAD_DIR"], "import_jobs")
    os.makedirs(folder)
    path = os.path.join(folder, "i1.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"run_id": run_id, "status": "running"}, fh)
    assert run_repair.repair() == []
    at = datetime.now().timestamp() - 61 * 60
    os.utime(path, (at, at))
    assert run_repair.repair() == [run_id]


def test_a_run_that_was_only_slow_wins(seller):
    """Its process still holds the state in memory and writes over what the repair put there."""
    run_id = start(silent=61)
    alive = SharedMemory.load("job1", os.environ["MEMORY_DIR"])
    assert run_repair.repair() == [run_id]
    alive.set_final_report("# 报告")
    alive.set_status("done")
    ms.finish_run(run_id, RUN_SUCCEEDED, report_path="job1")
    assert row(run_id)["status"] == RUN_SUCCEEDED
    snap = ask(seller, "GET", "/api/status/job1")
    assert snap["status"] == "done" and not snap.get("error")
    assert not run_repair.was_cut("job1", state())


def test_a_run_that_ends_at_the_same_moment_is_not_overwritten(seller, monkeypatch):
    run_id = start(silent=61)
    look = run_repair._stored

    def late(*args):
        found = look(*args)
        ms.finish_run(run_id, RUN_SUCCEEDED, report_path="job1")
        return found
    monkeypatch.setattr(run_repair, "_stored", late)
    assert run_repair.repair() == []
    assert row(run_id)["status"] == RUN_SUCCEEDED and state()["status"] == "running"


def test_two_processes_end_a_run_once(seller):
    run_id, closed = start(silent=61), []
    threads = [threading.Thread(target=lambda: closed.extend(run_repair.repair())) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert closed == [run_id]


def test_a_broken_state_file_keeps_no_other_run_open(seller):
    broken, whole = start(silent=61, job="job1"), start(silent=61, job="job2")
    with open(state_path("job1"), "w", encoding="utf-8") as fh:
        fh.write("{ not json")
    rest("job1", 61)
    assert sorted(run_repair.repair()) == sorted([broken, whole])


# ---- what it was blocking ---------------------------------------------------------------------------
def test_the_watched_folder_tries_the_same_files_again(seller):
    cid = company_of(SELLER)
    job = f"pickup-{cid}-abc"
    run_id = start(path=job, silent=61, job=job)
    assert run_repair.repair() == [run_id]
    assert row(run_id)["report_path"] == f"{job}-cut" and state(job)["status"] == "error"
    assert job not in file_pickup._tried(cid)
    start(path=job, silent=61, job=job)
    run_repair.repair()
    assert job in file_pickup._tried(cid)           # its own limit still holds


def test_an_account_can_be_deleted_again(seller):
    start(silent=61)
    body = {"password": "password1"}
    assert ask(seller, "POST", "/api/account/delete", body, 409)
    run_repair.repair()
    ask(seller, "POST", "/api/account/delete", body)


# ---- a run that breaks ---------------------------------------------------------------------------------
def test_a_run_that_breaks_early_ends_at_once(seller, monkeypatch):
    """Before this its row stayed "running" when the fault came before the workflow could note it."""
    run_id = ms.create_run(company_of(SELLER), "goal", kind=RUN_KIND_REPORT)
    memory = SharedMemory("early", os.environ["MEMORY_DIR"])
    memory.set_run_id(run_id)
    memory.set_company_id(company_of(SELLER))

    def work(*_args):
        raise RuntimeError("no")
    app._run_for(company_of(SELLER), memory, work)
    assert row(run_id)["status"] == RUN_FAILED and row(run_id)["report_path"] == "early"
    assert ask(seller, "GET", "/api/status/early")["status"] == "error"
    assert not run_repair.was_cut("early", state("early"))


@pytest.mark.parametrize("stored", ["none", "of another kind"])
def test_a_report_without_a_state_says_that_it_is_gone(seller, stored):
    run_id = start(silent=None, path=None if stored == "none" else "job9")
    run_repair.repair()
    assert "未正常完成" in ask(seller, "GET", f"/api/reports/{run_id}", status=404)["error"]
