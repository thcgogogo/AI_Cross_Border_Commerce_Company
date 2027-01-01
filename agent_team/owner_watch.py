"""
owner_watch.py — the owner of the site hears of a fault before a seller has to say so.

`patrol` looks every few minutes: it ends work that was cut off (run_repair.py) and sends the owner
one email when work failed, the timed work stopped, email stopped, a disk is nearly full, the nightly
backup did not work or a seller wrote. The same facts stand on /owner under "Problems" (`standing`), where nothing has to be sent.

  who looks   the built-in job "owner-watch", which runs with the timed work; and, where a worker of
              its own does that work, every web process after /healthz (`look_soon`), because a worker
              cannot say that it died. One of them wins each round (marks.claim).
  how often   at most one email an hour for the whole site, claimed before it is sent, in the
              database, so that several processes and a restart cannot send two. A fault that lasts is
              told once and again after a week. An email that could not be sent is tried again after
              six hours, and never counts as a new fault.
  what is in  counts, kinds and the address of /owner. No name, no file, no text of a message or an
  the email   error: those can hold a customer or a key.


A fault of the seller's own is shown and never told: no key, a refused key, an empty balance, a file
that does not fit. What failed is read from `runs`, `acq_drafts`, `agent_goals`, `scheduled_jobs` and
`deliveries`, never from the usage records, which a seller can switch off. The texts are English, because only the
owner reads them.
"""
import json
import logging
import os
import re
import shutil
import threading
import time
from collections import Counter
from datetime import datetime, timedelta

from sqlalchemy import or_

from . import (access, account_mail, acq_drafts, acq_videos, agent_store, config, delivery, file_pickup,
               marks, metrics_store, model_keys, operator_digest, run_repair, usage)
from .customers import CustomerStore
from .db import session_scope
from .models import (ACQ_VIDEOS, AGENT_FAILED, DELIVERY_FAILED, DELIVERY_SENT, DELIVERY_SKIPPED, RUN_FAILED,
                     RUN_KIND_ACQ_DRAFT, RUN_KIND_IMPORT, AcqDraft, AgentGoal, Company, Delivery, Run,
                     ScheduledJob, SupportMessage)

log = logging.getLogger("tangent")

ROUND = timedelta(minutes=4)            # the job comes every five minutes, give or take a second
HOUR = timedelta(hours=1)
AGAIN = timedelta(days=7)               # a fault that lasts
LATER = timedelta(hours=6)              # after an email that failed, or a fault that came back
SETTLED = timedelta(minutes=1)          # a row can become visible a moment after its own time
SHOWN_FOR, SHOWN = timedelta(days=14), 50

# Names of marks. All but the last say until when to be quiet; the last says up to when failed work
# and messages were told.
_PATROL, _MAIL, _TOLD, _SEEN = "watch:patrol", "watch:mail", "watch:told:", "watch:seen"

_STARTED = datetime.utcnow()            # of this process


# ---------------------------------------------------------------------------
# Is the site healthy. Each answer: {ok: True | False | None when it is not known, text}, and `at`
# when the text ends with a time, which the page writes in the owner's own time zone
# ---------------------------------------------------------------------------
def _worker(now, here):
    """The timed work: reports on a schedule, the morning summary, the watched folders."""
    if here:
        return {"ok": True, "text": "Runs inside the app."}
    beat = metrics_store.last_scheduler_heartbeat()
    beat = datetime.fromisoformat(beat) if beat else None
    allowed = timedelta(minutes=config.WORKER_SILENT_MINUTES)
    if beat and now - beat <= allowed:
        return {"ok": True, "text": "Working."}
    if now - _STARTED <= allowed:       # after a restart of everything, the app may be first
        return {"ok": None, "text": "Not known yet: the app has only just started."}
    if beat:
        return {"ok": False, "text": "Stopped. Its last sign of life:", "at": access._iso(beat)}
    return {"ok": False, "text": "Not running. Reports on a schedule and the morning summary do not go out."}


def _email(alerts=True):
    """The last email of which it is known what became of it. An alert that failed is left out
    (`alerts=False`) where that would cause the next one. An address that was refused says nothing
    about the mail server."""
    if not account_mail.on():
        return {"ok": None, "text": "Not set up. Nothing is sent, and problems are shown here only."}
    with session_scope() as s:
        rows = s.query(Delivery.channel, Delivery.status, Delivery.error, Delivery.created_at).filter(
            Delivery.channel.in_(account_mail.KINDS), Delivery.status != DELIVERY_SKIPPED,
            or_(Delivery.error.is_(None), Delivery.error != metrics_store.DELIVERY_UNCONFIRMED)
        ).order_by(Delivery.id.desc()).limit(50).all()
    for channel, status, error, at in rows:
        if status == DELIVERY_SENT:
            return {"ok": True, "text": "Working. The last email went out:", "at": access._iso(at)}
        if account_mail.not_the_server(error) or (channel == account_mail.ALERT and not alerts):
            continue
        return {"ok": False, "text": f"{account_mail._why(error)} The last email failed:",
                "at": access._iso(at)}
    return {"ok": None, "text": "Set up. Nothing has been sent yet."}


def _disk():
    """The fullest disk that holds data of the app."""
    fullest = None
    for name, folder in (("DATA_DIR", "data"), ("UPLOAD_DIR", "uploads"), ("OUTPUT_DIR", "outputs"),
                         ("MEMORY_DIR", "memory_store")):
        try:
            disk = shutil.disk_usage(config.data_path(name, folder))
        except OSError:
            continue
        full = 100 * disk.used / ((disk.used + disk.free) or 1)
        if fullest is None or full > fullest[0]:
            fullest = full, disk.free
    if fullest is None:
        return {"ok": None, "text": "Not known: the folders of the app could not be read."}
    full, free = fullest
    return {"ok": full < config.disk_full_percent(),
            "text": f"{int(full)}% full, {free / 1e9:,.1f} GB free."}


def _backup(now):
    """The last good backup of a server. scripts/backup.sh leaves its time in a file once all of it
    worked, and restore.sh the day that was brought back."""
    try:
        with open(os.path.join(config.data_path("MEMORY_DIR", "memory_store"), "last_backup"),
                  encoding="ascii") as fh:
            at = datetime.strptime(fh.read().strip(), "%Y-%m-%dT%H:%M:%SZ")
    except FileNotFoundError:
        return {"ok": None, "text": "None has been made yet. Section 3 of docs/ops.md says how to "
                                    "have one made every night."}
    except (OSError, ValueError):
        return {"ok": None, "text": "Not known: the time of the last one could not be read."}
    if now - at <= timedelta(hours=config.backup_late_hours()):
        return {"ok": True, "text": "Working. The last good one:", "at": access._iso(at)}
    return {"ok": False, "text": "Too long ago. backups/backup.log on the server says why. "
                                 "The last good one:", "at": access._iso(at)}


def health(now=None, here=False, alerts=True):
    """`here`: whether this process does the timed work itself. A computer of one's own has no
    nightly backup, so nothing is said about it there."""
    now = now or datetime.utcnow()
    return {"worker": _worker(now, here), "email": _email(alerts), "disk": _disk(),
            **({"backup": _backup(now)} if config.is_production() else {})}


# ---------------------------------------------------------------------------
# What failed
# ---------------------------------------------------------------------------
_PREFIX = re.compile(r"([A-Za-z_]\w*): ", re.ASCII)
_KEY = "The account's own AI key is missing, was refused or has no balance left."
_AI = "The AI provider refused the call or did not answer."
_THEIRS = "Something in the seller's files or settings stopped it. The seller sees what."
_CUT = "Cut off when the app stopped or restarted. The seller is asked to start again."
_LOG = "A fault inside the app. The server log has the details."


def _reason(error):
    """(what an error means in plain English, whether it is the seller's own matter). The text of
    an error never leaves this function: it can hold a file name, a customer or a key."""
    name = _PREFIX.match(error or "")
    if name is None:                    # written for the seller, by a workflow that checked the files
        return (_THEIRS, True) if error else ("The reason was not kept.", False)
    if name[1] == "KeyRefused":
        return _KEY, True
    if name[1] == "ProviderKeyMissing":
        return "There is no key in the .env file for the AI model of this work.", False
    if name[1] == "LLMError":
        return _AI, False
    return f"A fault inside the app ({name[1][:60]}).", False


def _state(job):
    """The stored state of a run, or {}."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", job or ""):
        return {}
    try:
        with open(os.path.join(config.data_path("MEMORY_DIR", "memory_store"), f"{job}.json"),
                  encoding="utf-8") as fh:
            state = json.load(fh)
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def _failed_runs(s, since, until):
    names = usage.pack()["work"]
    drafts = dict(s.query(AcqDraft.run_id, AcqDraft.kind).filter(AcqDraft.run_id.isnot(None)).join(
        Run, Run.id == AcqDraft.run_id).filter(Run.status == RUN_FAILED).all())
    rows = s.query(Run.id, Run.kind, Run.report_path, Run.started_at, Company.account_email).join(
        Company, Company.id == Run.company_id).filter(
            Run.status == RUN_FAILED, Run.finished_at > since, Run.finished_at <= until,
            # On the day of the first repair, runs from long ago come to an end as well.
            Run.started_at > since - AGAIN,
            # The others of this kind stand in `acq_drafts`, with the reason.
            or_(Run.kind != RUN_KIND_ACQ_DRAFT, Run.report_path == run_repair.CUT)
        ).order_by(Run.id.desc()).limit(SHOWN).all()
    for run_id, kind, path, started, email in rows:
        state = _state(path)
        if run_repair.was_cut(path, state):
            why, theirs = _CUT, False
        elif kind == RUN_KIND_IMPORT:
            why, theirs = "Some files could not be read. The seller sees which and can try again.", True
        else:
            why, theirs = _reason(state.get("error"))
        kind = drafts.get(run_id, kind)
        yield {"at": started, "account": email, "work": names.get(kind, kind), "why": why,
               "seller": theirs}


def _failed_drafts(s, since, until):
    """Answers and texts of a model. Where the server's keys pay, a refusal is the owner's matter."""
    names, pays = usage.pack()["work"], {}
    rows = s.query(AcqDraft, Company.account_email).join(
        Company, Company.id == AcqDraft.company_id).filter(
            AcqDraft.updated_at > since, AcqDraft.updated_at <= until,
            or_(AcqDraft.audit_warning.isnot(None), AcqDraft.kind == ACQ_VIDEOS)
        ).order_by(AcqDraft.id.desc()).limit(SHOWN).all()
    for row, email in rows:
        if row.kind == ACQ_VIDEOS:
            try:
                videos = (acq_drafts.read(row.facts_json) or {}).get("videos") or {}
            except (ValueError, TypeError):
                continue
            if any(v.get("error") == acq_videos.FAILED for v in videos.values()):
                yield {"at": row.updated_at, "account": email, "work": "Product video", "why": _LOG,
                       "seller": False}
            continue
        asked = row.audit_warning.startswith("模型")          # acq_writer.WriterError
        if asked and row.company_id not in pays:
            pays[row.company_id] = model_keys.payer(row.company_id).server
        theirs = asked and not pays[row.company_id]
        yield {"at": row.updated_at, "account": email, "work": names.get(row.kind, row.kind),
               "why": (_AI if not theirs else "The AI gave no answer that could be used, on the "
                       "seller's own key. The seller sees why.") if asked else _LOG,
               "seller": theirs}


def _failed_goals(s, since, until):
    """Goals of the agent that a fault of the app ended. What it could not do is in its report."""
    for at, email in s.query(AgentGoal.finished_at, Company.account_email).join(
            Company, Company.id == AgentGoal.company_id).filter(
                AgentGoal.state == AGENT_FAILED, AgentGoal.finished_at > since,
                AgentGoal.finished_at <= until).order_by(AgentGoal.id.desc()).limit(SHOWN):
        yield {"at": at, "account": email, "work": "Agent", "why": _LOG, "seller": False}


def _failed_jobs(s, since, until):
    """The morning summary and the watched folder keep no run. One that failed without a line
    anywhere else broke off, and only the server log says why."""
    names = {operator_digest.JOB_KIND: "Morning summary", file_pickup.JOB_KIND: "Watched folder"}
    for job, email in s.query(ScheduledJob, Company.account_email).join(
            Company, Company.id == ScheduledJob.company_id).filter(
                ScheduledJob.engine_kind.in_(names), ScheduledJob.last_status == RUN_FAILED,
                ScheduledJob.last_run_at > since, ScheduledJob.last_run_at <= until):
        about = job.last_run_at - HOUR
        known = s.query(Delivery.id).filter(Delivery.job_id == job.id, Delivery.created_at > about) \
            if job.engine_kind == operator_digest.JOB_KIND else s.query(Run.id).filter(
                Run.company_id == job.company_id, Run.report_path.like("pickup-%"),
                Run.status == RUN_FAILED, Run.finished_at > about)
        if not known.first():
            yield {"at": job.last_run_at, "account": email, "work": names[job.engine_kind],
                   "why": "It could not be done. The server log has the details.", "seller": False}


def _not_delivered(s, since, until):
    """Reports and summaries that did not reach the seller. They never cause an email of their own:
    when the mail server is the reason, `_email` says so once."""
    for row, by_run, by_job in s.query(Delivery, Run.company_id, ScheduledJob.company_id).outerjoin(
            Run, Run.id == Delivery.run_id).outerjoin(
                ScheduledJob, ScheduledJob.id == Delivery.job_id).filter(
                    Delivery.status == DELIVERY_FAILED, Delivery.created_at > since,
                    Delivery.created_at <= until,
                    or_(Delivery.run_id.isnot(None), Delivery.job_id.isnot(None))
                ).order_by(Delivery.id.desc()).limit(SHOWN).all():
        mail = row.channel == "email"
        email = s.query(Company.account_email).filter(Company.id == (by_run or by_job)).scalar()
        yield {"at": row.created_at, "account": email or "", "sending": True,
               "work": "Sending a report " + ("by email" if mail else "to a WeCom group"),
               "why": account_mail._why(row.error) if mail else
               "The seller's WeCom group did not take it.", "seller": not mail}


def problems(since, until=None):
    """[{at, account, work, why, seller}] of what failed after `since`, the newest first. `seller`:
    the seller can put it right and nobody else."""
    until = until or datetime.utcnow()
    with session_scope() as s:
        found = [one for look in (_failed_runs, _failed_drafts, _failed_goals, _failed_jobs,
                                  _not_delivered)
                 for one in look(s, since, until)]
    return sorted(found, key=lambda one: one["at"], reverse=True)


def standing(here=False):
    """What "Problems" on /owner shows."""
    now = datetime.utcnow()
    found = problems(now - SHOWN_FOR, now)
    return {"health": health(now, here), "days": SHOWN_FOR.days,
            "failed": [{**one, "at": access._iso(one["at"])} for one in found[:SHOWN]],
            "more": len(found) > SHOWN}


# ---------------------------------------------------------------------------
# Telling the owner
# ---------------------------------------------------------------------------
_LASTING = {"worker": "The timed work has stopped: reports on a schedule and the morning summaries "
                      "do not go out.",
            "email": "Email does not work, or did not for a while: one could not be sent.",
            "disk": "A disk of the server is nearly full.",
            "backup": "There has been no good backup of the site for too long."}
_TEXT = """{site} found something that needs you.

{lines}

Open the owner page for the details:

{page}

You get at most one email like this an hour, and none while all is well. A fault that lasts is
mentioned again after a week. It was sent automatically, so please do not reply.
"""


def _tell(owner, lines):
    """Send it by email, else to the owner's own WeCom group. Returns whether either took it."""
    site = " ".join(config.product_name().split())
    text = _TEXT.format(site=site, page=f"{config.app_base_url()}/owner",
                        lines="\n".join(f"- {line}" for line in lines))
    if account_mail.on() and account_mail._send(
            account_mail.ALERT, owner["email"], f"{site}: something needs your attention", text)["sent"]:
        return True
    group = _group(owner)
    return bool(group) and json.loads(delivery._attempt(
        "wechat_alert", lambda _kind: delivery.send_wechat_webhook(group, text)))["ok"]


def _group(owner):
    with session_scope() as s:
        company = s.query(Company.id).filter(Company.account_email == owner["email"]).scalar()
    return metrics_store.get_branding(company)["wechat_webhook"] if company else ""


def _new_messages(since, until):
    with session_scope() as s:
        return s.query(SupportMessage.id).filter(
            SupportMessage.from_owner.is_(False), SupportMessage.read_at.is_(None),
            SupportMessage.created_at > since, SupportMessage.created_at <= until).count()


def alert(now, here):
    """Send the owner one email when there is something new to say."""
    until = now - SETTLED
    seen = marks.get(_SEEN)
    if seen is None:                        # the first look ever: what came before is on /owner
        marks.put(_SEEN, until)
        seen = until
    now_wrong = []
    for name, state in health(now, here, alerts=False).items():
        if state["ok"]:
            marks.no_later_than(_TOLD + name, now + LATER)    # it may come back
        elif state["ok"] is False and (marks.get(_TOLD + name) or now) <= now:
            now_wrong.append(name)
    since = max(seen, now - AGAIN)
    failed = Counter(one["work"] for one in problems(since, until)
                     if not one["seller"] and not one.get("sending"))
    messages = _new_messages(since, until)
    if not (now_wrong or failed or messages):
        return False
    store = CustomerStore()
    owner = store.get_by_id(store.owner_id())
    if not owner or not (account_mail.on() or _group(owner)):
        return False                        # nobody to tell, or no way to: /owner shows it all
    if not marks.claim(_MAIL, now, now + HOUR):
        return False
    lines = [_LASTING[name] for name in now_wrong]
    if failed:
        lines.append("Work that failed: " + ", ".join(
            f"{work} ({n})" for work, n in failed.most_common()) + ".")
    if messages:
        lines.append(f"New messages from sellers: {messages}.")
    if not _tell(owner, lines):
        marks.put(_MAIL, now + LATER)
        return False
    for name in now_wrong:
        marks.put(_TOLD + name, now + AGAIN)
    marks.put(_SEEN, until)
    return True


def patrol(here=False, now=None):
    """One round, by whichever process comes first. `here`: this process does the timed work."""
    now = now or datetime.utcnow()
    if marks.claim(_PATROL, now, now + ROUND):
        run_repair.repair(now)
        agent_store.cut_off_everywhere()        # their sellers are asked whether to go on
        alert(now, here)


_NEXT = {"look": 0.0}
_LOOKING = threading.Lock()


def look_soon():
    """A round in the background, for a web process that does no timed work of its own. Asked
    after every /healthz, so it asks the database once a minute at most."""
    with _LOOKING:
        if time.monotonic() < _NEXT["look"]:
            return
        _NEXT["look"] = time.monotonic() + 60

    def go():
        try:
            patrol()
        except Exception:  # noqa: BLE001 — the next round tries again
            log.exception("looking for problems failed")
    threading.Thread(target=go, daemon=True).start()
