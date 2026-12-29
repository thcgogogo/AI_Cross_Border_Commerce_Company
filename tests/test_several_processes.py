"""
test_several_processes.py — a server runs four web processes, and any of them may answer.

An import of old files runs in one of them. The others know it only from its record, and used to
call it interrupted while it ran, offer to do it again, and say "unknown" once it was done.

Network-free, no real model. Run from the project root:

    .venv/bin/python -m pytest tests/test_several_processes.py -v
"""
import io
import os
import subprocess
import sys
import threading

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import acq_pictures, acq_videos, db, file_lock, metrics_store  # noqa: E402
from tests import test_sellers_pay as pay  # noqa: E402
from tests.test_sellers_pay import key, site, wire  # noqa: E402,F401  (fixtures)

URL = "/api/company-brain/import"
HOLDER = ("import sys; from agent_team import file_lock; held = file_lock.take(sys.argv[1]); "
          "print('held' if held else 'taken', flush=True); sys.stdin.read()")


@pytest.fixture
def other_process():
    """Another process of the app, which holds a lock until it is told to stop."""
    running = []

    def hold(path):
        p = subprocess.Popen([sys.executable, "-c", HOLDER, path], cwd=ROOT, text=True,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        running.append(p)
        assert p.stdout.readline().strip() == "held"
        return p
    yield hold
    for p in running:
        p.kill()
        p.communicate()


def _import(client):
    """Start an import and forget it, as a process that did not start it."""
    r = client.post(URL, data={"files": (io.BytesIO("日期,销售额\n2026-01-01,5\n".encode()), "old.csv")})
    assert r.status_code == 200, r.get_json()
    return r.get_json()["job_id"]


def test_an_import_in_another_process_is_not_called_interrupted(site, key, monkeypatch):  # noqa: F811
    go, started = threading.Event(), []

    def slow(_text, _company, run_id, **_how):
        started.append(run_id)
        assert go.wait(20)
        return 3
    monkeypatch.setattr(metrics_store, "extract_metrics_to_db", slow)
    job = _import(site.seller)
    pay.until(lambda: started, "the start")
    app.IMPORT_JOBS.pop(job)
    try:
        seen = site.seller.get(f"{URL}/{job}").get_json()
        assert (seen["status"], seen["can_retry"]) == ("running", False)
        assert seen["files"][0]["status"] == "working"
        assert site.seller.post(f"{URL}/{job}/retry").status_code == 409
    finally:
        go.set()
    pay.until(lambda: site.seller.get(f"{URL}/{job}").get_json()["status"] == "done", "the import")
    seen = site.seller.get(f"{URL}/{job}").get_json()
    assert (seen["done"], seen["can_retry"], len(started)) == (1, False, 1)
    # What was in the files is not kept once nothing can be tried again.
    assert app._load_import_job(job)["_inputs"] == []


def test_an_import_of_a_process_that_died_can_be_tried_again(  # noqa: F811
        site, key, other_process, monkeypatch):  # noqa: F811
    def fails(*_a, **_k):
        raise RuntimeError("no answer")
    monkeypatch.setattr(metrics_store, "extract_metrics_to_db", fails)
    job = _import(site.seller)
    pay.until(lambda: app.IMPORT_JOBS[job]["status"] == "error", "the import")
    app._import_job_lock(job, wait=20).close()
    record = {**app.IMPORT_JOBS.pop(job), "status": "running"}
    app._persist_import_job(record)

    working = other_process(app._import_job_path(job)[:-len(".json")] + ".lock")
    assert site.seller.get(f"{URL}/{job}").get_json()["status"] == "running"
    working.kill()
    working.wait()
    assert site.seller.get(f"{URL}/{job}").get_json()["status"] == "interrupted"

    monkeypatch.setattr(metrics_store, "extract_metrics_to_db", lambda *_a, **_k: 1)
    assert site.seller.post(f"{URL}/{job}/retry").get_json()["retrying"] == 1
    pay.until(lambda: site.seller.get(f"{URL}/{job}").get_json()["status"] == "done", "the import")


def test_an_upload_waits_for_one_in_another_process(site, other_process):  # noqa: F811
    company, answers = pay.company(pay.SELLER), []
    lock = os.path.join(os.environ["DATA_DIR"], "locks", f"upload-{company}.lock")
    working = other_process(lock)

    def upload():
        answers.append(site.seller.post("/api/uploads", data={
            "files": (io.BytesIO(b"a,b\n1,2\n"), "new.csv")}))
    thread = threading.Thread(target=upload)
    thread.start()
    thread.join(0.5)
    assert thread.is_alive() and not answers, "it did not wait"
    working.kill()
    working.wait()
    thread.join(20)
    assert answers[0].status_code == 200


def test_a_lock_is_given_back_when_it_is_closed(tmp_path):
    path = str(tmp_path / "x" / "a.lock")
    held = file_lock.take(path)
    assert file_lock.take(path) is None and file_lock.take(path, wait=0.05) is None
    held.close()
    file_lock.take(path).close()


def test_only_the_owner_spends_the_search_key_of_the_site(site, monkeypatch):  # noqa: F811
    monkeypatch.setenv("MI_SEARCH_BACKEND", "mock")
    asked = []
    monkeypatch.setattr(app, "_collect_market_intel_pool", lambda: asked.append(1) or {"period_label": "x"})
    r = site.seller.post("/api/market-intel/collect")
    assert (r.status_code, r.get_json()["code"], asked) == (403, "owner_only", [])
    assert site.owner.post("/api/market-intel/collect").status_code == 200 and asked
    monkeypatch.setenv("SELLERS_PAY_FOR_AI", "0")
    assert site.seller.post("/api/market-intel/collect").status_code == 200


@pytest.mark.parametrize("name", ["photos", "videos"])
def test_large_work_waits_for_another_process(name, tmp_path, monkeypatch, other_process):
    """Four processes with one large photo or video each fill a server with 4 GB: Linux then ends one
    of them, with everything that runs in it. Seen in the rehearsal of 2026-12-29."""
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    db.init_db(str(tmp_path / "brain.db"))
    did, ends = [], []

    def opened(*_a, **_k):
        did.append(1)
        raise acq_pictures.ProductError("stop here")
    monkeypatch.setattr(acq_pictures, "_photo", opened)
    monkeypatch.setattr(acq_videos, "_render", opened)
    monkeypatch.setattr(acq_videos, "_change", lambda *_a, **_k: None)

    def work():
        if name == "videos":
            return acq_videos.make(1, "amazon", "B0ABCD1234", "shopify", "x")
        try:
            acq_pictures.draw(1, {}, {"photo": "x"}, {})
        except acq_pictures.ProductError as e:
            ends.append((e.status, str(e)))
    lock = tmp_path / "locks" / f"{name}.lock"
    working = other_process(str(lock))
    thread = threading.Thread(target=work)
    thread.start()
    thread.join(0.5)
    assert thread.is_alive() and not did, "it did not wait"
    working.kill()
    working.wait()
    thread.join(20)
    assert did == [1]
    # Nobody waits for ever: the seller is told to come back.
    monkeypatch.setattr(acq_pictures, "WAIT", 0.05)
    other_process(str(lock))
    if name == "photos":
        work()
        assert did == [1] and ends[-1] == (503, acq_pictures.BUSY)
