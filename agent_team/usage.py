"""
usage.py — 使用记录: what the owner of the site may see about how each account uses the app
(docs/usage-records.md). This module writes it; usage_report.py reads it for /owner and
sales_totals.py keeps the monthly sales.

Four rules hold everywhere:

    asked first     nothing is recorded for an account until it has seen the current notice, and
                    nothing while its switch is off
    a list, no more only the pages, actions and file kinds named in usage.yaml are ever stored
    no contents     never what was typed, a file or product name, a buyer, an address or a key.
                    An error is kept as its code or the name of its class, never its message
    never in the way recording fails in silence: no page and no run may stop because of it
"""
import functools
import logging
from datetime import timedelta

from . import acq_costs, config, providers
from .acq_costs import PackError
from .db import session_scope
from .models import (RUN_KIND_ACQ_DRAFT, RUN_KINDS, RUN_SUCCEEDED, USAGE_ACTION, USAGE_ERROR,
                     USAGE_PAGE, USAGE_RUN, AcqDraft, FusionConversation, FusionMessage, Run,
                     SalesTotal, UsageChoice, UsageEvent, UsageModelCall)
from .operator_items import business_today

log = logging.getLogger("tangent.usage")

AT_SIGN_UP, ON_NOTICE, IN_SETTINGS = PLACES = ("signup", "notice", "settings")
SEVERAL = "several"                     # the model of one answer that several gave together


# ---------------------------------------------------------------------------
# What may be recorded
# ---------------------------------------------------------------------------
@functools.lru_cache(maxsize=1)
def pack():
    """usage.yaml, read once: every request asks for it."""
    name = "usage"
    return acq_costs.need(acq_costs.load_yaml(name), name, (
        "notice", "visit_gap_minutes", "last_step_minutes", "pages", "areas", "ignored",
        "sales_actions", "work", "file_kinds", "file_endings", "sources", "platforms"))


@functools.lru_cache(maxsize=1)
def actions():
    """{key: (area, English name)} in the order of the file."""
    return {key: (area, entry[0]) for area, of in pack()["areas"].items()
            for key, entry in of.items()}


@functools.lru_cache(maxsize=1)
def _routes():
    """{(True for a download, function of app.py, kind or ""): action}."""
    out = {}
    for of in pack()["areas"].values():
        for key, (_label, *functions) in of.items():
            for spec in functions:
                get, _, name = spec.rpartition(" ")
                name, _, kind = name.partition("@")
                if out.setdefault((bool(get), name, kind), key) != key:
                    raise PackError(f"usage.yaml: '{spec}' belongs to two actions")
    return out


def validate_pack():
    """Called at boot, so a broken file stops the start instead of losing records in silence."""
    rules = pack()
    _routes()
    keys = [key for of in rules["areas"].values() for key in of]
    problems = [f"'{k}' is listed twice" for k in keys if keys.count(k) > 1]
    problems += [f"unknown action '{k}'" for k in rules["sales_actions"] if k not in keys]
    problems += [f"no name for runs of kind '{k}'" for k in RUN_KINDS if k not in rules["work"]]
    problems += [f"'{name}' is longer than its column" for names, most in (
        ((*keys, *rules["pages"]), 64), (rules["work"], 32), (rules["sources"], 16),
        ((rules["notice"],), 16)) for name in names if len(name) > most]
    if problems:
        raise PackError("usage.yaml: " + "; ".join(dict.fromkeys(problems)))


def action_of(method, function, kind=""):
    """The action one request is, or None when it is not one to record."""
    if method in ("HEAD", "OPTIONS"):
        return None
    download, routes = method == "GET", _routes()
    return routes.get((download, function, "")) or routes.get((download, function, kind or ""))


def page_of(path):
    """The address of a page without its numbers, or None when it is not on the list."""
    if not isinstance(path, str) or len(path) > 200:
        return None
    path = "/" + "/".join(p for p in path.split("/") if p and not p.isdigit())
    return path if path in pack()["pages"] else None


# ---------------------------------------------------------------------------
# What the seller was told and chose
# ---------------------------------------------------------------------------
def _latest(session, company_id):
    return (session.query(UsageChoice).filter_by(company_id=company_id)
            .order_by(UsageChoice.id.desc()).first())


def recorded(session, company_id):
    row = _latest(session, company_id) if config.usage_records() and company_id else None
    return bool(row and row.recording and row.notice == pack()["notice"])


def is_on(company_id):
    """Whether this account is recorded right now."""
    with session_scope() as session:
        return recorded(session, company_id)


def asked():
    """The accounts that ever answered a notice, for the work of every night."""
    with session_scope() as session:
        return [cid for cid, in session.query(UsageChoice.company_id).distinct()]


def standing(company_id):
    """What the page needs to know: {available, recording, asked, ...}. `asked` is False until
    the seller has answered the current notice."""
    with session_scope() as session:
        row = _latest(session, company_id)
        asked = bool(row and row.notice == pack()["notice"])
        return {"available": config.usage_records(), "asked": asked,
                "recording": config.usage_records() and asked and bool(row.recording),
                "since": row.created_at.isoformat() if row else None,
                "notice": pack()["notice"], "keep_days": config.usage_keep_days(),
                "contact": config.site_contact()}


def choose(company_id, recording, place):
    """Store the seller's answer to the current notice. Switched off, the sales totals go at
    once: they are worked out from the seller's files, not recorded as something happens."""
    if place not in PLACES:
        raise ValueError(place)
    with session_scope() as session:
        session.add(UsageChoice(company_id=company_id, notice=pack()["notice"],
                                recording=bool(recording), place=place))
        if not recording:
            session.query(SalesTotal).filter_by(company_id=company_id).delete()


def clear(company_id):
    """Delete everything recorded about an account so far. What it chose stays."""
    with session_scope() as session:
        for table in (UsageEvent, UsageModelCall, SalesTotal):
            session.query(table).filter_by(company_id=company_id).delete()


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------
def quietly(write):
    """Recording never stops what it records."""
    @functools.wraps(write)
    def safe(*args, **kwargs):
        try:
            return write(*args, **kwargs)
        except Exception as e:                      # noqa: BLE001 — by design, see above
            # The name of the error only: its text can hold what the seller typed.
            log.warning("usage: %s failed (%s)", write.__name__, type(e).__name__)
            return None
    return safe


def _code(value):
    """A short name out of a code or an exception's class: letters, digits, "_", "." and "-"."""
    text = "".join(c for c in str(value or "") if c.isascii() and (c.isalnum() or c in "_.-"))
    return text[:64] or None


def _add(company_id, kind, name, **values):
    with session_scope() as session:
        if not recorded(session, company_id):
            return False
        session.add(UsageEvent(company_id=company_id, kind=kind, name=name,
                               day=business_today(), **values))
    return True


@quietly
def page(company_id, path):
    name = page_of(path)
    return _add(company_id, USAGE_PAGE, name) if name else False


@quietly
def action(company_id, name, *, status=200, reason=None, took_ms=None, files=0, file_bytes=None,
           file_kinds=()):
    """The seller did something. `file_kinds` are names of usage.yaml; others are dropped."""
    if name not in actions():
        return False
    known = {*pack()["file_kinds"], *pack()["file_endings"]}
    return _add(company_id, USAGE_ACTION, name, ok=status < 400, status=status,
                reason=_code(reason), took_ms=took_ms, files=files or None,
                file_bytes=file_bytes if files else None,
                file_kinds=",".join(sorted({k for k in file_kinds if k in known}))[:255] or None)


@quietly
def error(company_id, function, *, status=500, reason=None, took_ms=None):
    """A request that is no action failed inside the app. `function` is its name in app.py."""
    return _add(company_id, USAGE_ERROR, _code(function) or "unknown", ok=False, status=status,
                reason=_code(reason), took_ms=took_ms)


@quietly
def run_ended(run_id):
    """Work in the background came to its end, whoever or whatever started it."""
    with session_scope() as session:
        run = session.get(Run, run_id)
        if run is None or not run.company_id:
            return False
        company_id, kind, status = run.company_id, run.kind, run.status
        took = int((run.finished_at - run.started_at).total_seconds() * 1000) \
            if run.finished_at and run.started_at else None
    return _add(company_id, USAGE_RUN, kind[:64], ok=status == RUN_SUCCEEDED,
                reason=None if status == RUN_SUCCEEDED else status, took_ms=took)


def _price(model, input_tokens, output_tokens):
    """The catalogue price in ¥, or None when the catalogue has none for this model."""
    row = config.get_model(model) or {}
    if row.get("input_per_mtok") is None or row.get("output_per_mtok") is None:
        return None
    return config.cost_cny(model, input_tokens, output_tokens)


@quietly
def model_call(run_id, model, input_tokens, output_tokens):
    """A model answered inside a run. The run says for whom and what for, so this also holds in
    a thread of its own."""
    if not run_id:
        return False
    provider = config.provider_for(model)
    with session_scope() as session:
        run = session.get(Run, run_id)
        if run is None or not recorded(session, run.company_id):
            return False
        work = run.kind
        if work == RUN_KIND_ACQ_DRAFT:
            draft = session.query(AcqDraft.kind).filter_by(run_id=run_id).first()
            work = draft[0] if draft and draft[0] in pack()["work"] else work
        session.add(UsageModelCall(
            company_id=run.company_id, work=work[:32], provider=provider, model=str(model)[:64],
            own_key=provider in providers.own_providers(),
            input_tokens=int(input_tokens or 0), output_tokens=int(output_tokens or 0),
            cost_cny=_price(model, input_tokens, output_tokens), day=business_today()))
    return True


@quietly
def joint_answer(company_id, account_id, conversation_id):
    """The newest answer of a Fusion conversation, which stores what its models cost together."""
    with session_scope() as session:
        row = (session.query(FusionMessage).join(
                   FusionConversation, FusionConversation.id == FusionMessage.conversation_id)
               .filter(FusionConversation.account_id == str(account_id),
                       FusionMessage.conversation_id == conversation_id,
                       FusionMessage.role == "assistant")
               .order_by(FusionMessage.message_index.desc()).first())
        if (row is None or not recorded(session, company_id)
                or not (row.input_tokens or row.output_tokens)):
            return False
        names = [m for m in (row.models_used or "").split(",") if m.strip()]
        one = names[0].strip() if len(names) == 1 else None
        session.add(UsageModelCall(
            company_id=company_id, work="fusion",
            provider=config.provider_for(one) if one else None, model=(one or SEVERAL)[:64],
            own_key=False, input_tokens=row.input_tokens or 0,
            output_tokens=row.output_tokens or 0, cost_cny=row.cost_yuan, day=business_today()))
    return True


# ---------------------------------------------------------------------------
# Every night
# ---------------------------------------------------------------------------
def oldest_day():
    """The first day that is still kept."""
    return business_today() - timedelta(days=config.usage_keep_days())


def prune():
    """Delete what is older than USAGE_KEEP_DAYS, of every account."""
    first, gone = oldest_day(), 0
    with session_scope() as session:
        for table, day in ((UsageEvent, UsageEvent.day), (UsageModelCall, UsageModelCall.day),
                           (SalesTotal, SalesTotal.date_to)):
            gone += session.query(table).filter(day < first).delete()
    return gone
