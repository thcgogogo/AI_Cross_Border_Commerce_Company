"""
run_repair.py — work that a restart or a crash cut off. Without this its row in `runs` says
"running" for ever: the page waits for a report that never comes, and nobody hears of it.

`repair` runs every few minutes (owner_watch.patrol). It ends a run that has given no sign of life
for config.run_silent_minutes(), counted from the last sign and never from the start:

  - A run writes its stored state (<MEMORY_DIR>/<job>.json, for a history import its own record)
    at every step, so the time of that file is its last sign of life. It is on the disk all
    processes share, so none of them takes the work of another one for dead.
  - Answers and drafts of a model have no such file. They take minutes at most and count from
    their start; their pages notice an interruption by themselves (acq_drafts.state).

The row changes only while it still says "running", in one statement, and the stored state changes
with it. Work that was only slow and finishes after all still wins: metrics_store.finish_run and
memory.SharedMemory write over what was put here.

There is no status of its own for it, because that would need a change of the database. The row says
"failed", and `was_cut` knows the difference: from the stored state, or from the end of report_path.
"""
import json
import logging
import os
from collections import namedtuple
from datetime import datetime, timedelta

from . import config, usage
from .db import session_scope
from .memory import SharedMemory
from .models import RUN_FAILED, RUN_KIND_IMPORT, RUN_RUNNING, RUN_SUCCEEDED, Run

log = logging.getLogger("tangent")

# What the seller reads where the report would have been.
INTERRUPTED = "程序中途停了，这次没有做完。请重新开始。"
# The end of a report_path without a stored state behind it. 自动收取文件 counts its own ("-cut")
# and tries the same files again (file_pickup._tried).
CUT = "-cut"

_Stored = namedtuple("_Stored", "job status touched")


def _utc(stamp):
    return datetime(1970, 1, 1) + timedelta(seconds=stamp)


def _stored(wanted, since):
    """{run id: its stored state} for these runs. Only files written after `since` are opened: a
    run writes its file for the first time when it starts."""
    folders = (config.data_path("MEMORY_DIR", "memory_store"),
               os.path.join(config.data_path("UPLOAD_DIR", "uploads"), "import_jobs"))
    found = {}
    for folder in folders:
        for name in os.listdir(folder) if os.path.isdir(folder) else ():
            path = os.path.join(folder, name)
            try:
                if not name.endswith(".json") or _utc(os.path.getmtime(path)) < since:
                    continue
                with open(path, encoding="utf-8") as fh:
                    state = json.load(fh)
                touched = _utc(os.path.getmtime(path))
            except (OSError, ValueError):
                continue
            if isinstance(state, dict) and state.get("run_id") in wanted:
                found[state["run_id"]] = _Stored(name[:-len(".json")], state.get("status"), touched)
    return found


def _close(run_id, kind, path, stored, now):
    """End one run. Returns whether it was still open."""
    job = stored.job if stored and kind != RUN_KIND_IMPORT else None
    if job and stored.status == "done":         # finished; only the row was never written
        status, path = RUN_SUCCEEDED, job
    else:
        status = RUN_FAILED
        path = path + CUT if (path or "").startswith("pickup-") else job or CUT
    with session_scope() as session:
        if not session.query(Run).filter(Run.id == run_id, Run.status == RUN_RUNNING).update(
                {"status": status, "finished_at": now, "report_path": path},
                synchronize_session=False):
            return False
        if job and stored.status not in ("done", "error"):
            # Before the row is stored: when this fails, both stay as they are until next time.
            memory = SharedMemory.load(job, config.data_path("MEMORY_DIR", "memory_store"))
            if memory:
                memory.set_error(INTERRUPTED, interrupted=True)
    return True


def repair(now=None):
    """End every run that has been silent for too long. Returns their ids."""
    now = now or datetime.utcnow()
    late = now - timedelta(minutes=config.run_silent_minutes())
    with session_scope() as session:
        quiet = [tuple(row) for row in session.query(
            Run.id, Run.kind, Run.report_path, Run.started_at).filter(
                Run.status == RUN_RUNNING, Run.started_at < late)]
    if not quiet:
        return []
    states = _stored({row[0] for row in quiet},
                     min(row[3] for row in quiet) - timedelta(minutes=1))
    closed = []
    for run_id, kind, path, started in quiet:
        state = states.get(run_id)
        if state and state.touched >= late:
            continue                                        # it gave a sign of life since
        try:
            if _close(run_id, kind, path, state, now):
                closed.append(run_id)
                if started > now - timedelta(days=1):       # older ones would all count as today's
                    usage.run_ended(run_id)
        except Exception as e:  # noqa: BLE001 — one broken file must not keep the others open
            log.warning("run %s could not be closed: %s", run_id, type(e).__name__)
    if closed:
        log.info("closed %d interrupted runs", len(closed))
    return closed


def was_cut(path, state):
    """Whether a failed run was cut off, from its report_path and its stored state."""
    return bool((state or {}).get("interrupted")) or (path or "").endswith(CUT)
