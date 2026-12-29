"""
acq_drafts.py — AI 获客: what every text a model drafts has in common (design doc: "AI 获客:
design of the first six features", steps 4 and 6): Listing 改进 and the messages of
邀请与样品跟进. 找点子 (disc_ideas) keeps its lists of searches here too, sorted instead of written.

One text is worked on in one `acq_drafts` row:

    saved    what the seller typed in is stored; nothing written yet
    writing  a model is drafting in the background (run_id says which run)
    draft    there is a text to edit and copy
    used     the seller put it on the platform

A row is claimed for one run in one statement, so two clicks cannot both start a model, and a
run that comes back late changes nothing. The model cost is kept with the run. What the seller
types in and the texts are encrypted when the install has keys.
"""
import json
from datetime import datetime, timedelta

from sqlalchemy import and_, or_

from . import acq_writer, config, crypto, metrics_store, providers, site_owner, usage
from .acq_costs import ProductError
from .db import session_scope
from .models import (ACQ_DRAFT_OPEN, ACQ_DRAFT_SAVED, ACQ_DRAFT_USED, ACQ_DRAFT_WRITING,
                     RUN_FAILED, RUN_KIND_ACQ_DRAFT, RUN_SUCCEEDED, AcqDraft)

INTERRUPTED = "上次没有写完，程序中途停了。请再试一次。"


class NoModel(ProductError):
    """No model key is configured."""


def read(text):
    plain = crypto.decrypt_string_strict(text)
    return json.loads(plain) if plain else None


def write(value):
    return crypto.encrypt_string(json.dumps(value, ensure_ascii=False))


# ---------------------------------------------------------------------------
# What the seller types in
# ---------------------------------------------------------------------------
def line(value, label, most, problems):
    text = " ".join(value.split()) if isinstance(value, str) else ""
    if len(text) > most:
        problems.append(f"{label}太长，最多 {most} 个字符。")
    return text


def lines(value, label, count, most, problems):
    """One entry per line, each one once."""
    rows = value if isinstance(value, list) else str(value or "").replace("\r", "\n").split("\n")
    out = [t for t in (line(v, label, most, problems) for v in rows) if t]
    if len(out) > count:
        problems.append(f"{label}最多 {count} 条。")
    return list(dict.fromkeys(out))


# ---------------------------------------------------------------------------
# One run of a model
# ---------------------------------------------------------------------------
def _cutoff(minutes):
    return datetime.utcnow() - timedelta(minutes=minutes)


def state(row, minutes):
    """(state, why the last attempt failed). A run not back after `minutes` was interrupted."""
    if row.state == ACQ_DRAFT_WRITING and row.updated_at < _cutoff(minutes):
        return (ACQ_DRAFT_OPEN if row.body else ACQ_DRAFT_SAVED), INTERRUPTED
    return row.state, row.audit_warning or ""


def need_model(company_id, work="写文案"):
    """The model that will write."""
    name = acq_writer.model()
    if name is None and not providers.server_pays():
        raise NoModel(providers.why_no_model() or providers.NO_KEY)
    if name is None:
        key = config.PROVIDERS[config.provider_for(config.acq_writer_model())]["env_key"]
        without = f"{work}要用到模型，但还没有配置 API 密钥。请在「设置」页面填写你自己的密钥，"
        raise NoModel(site_owner.said(
            company_id, seller=f"{without}然后再试。", owner=f"{without}或者在服务器的 .env 中设置 "
            f"{key}（其他模型的密钥也可以），然后再试。"))
    return name


def claim(company_id, draft_id, title, minutes, busy="已经在写了，请等一会儿。"):
    """Claim a row for one new run and return the run's id."""
    run_id = metrics_store.create_run(company_id, title, kind=RUN_KIND_ACQ_DRAFT)
    with session_scope() as session:
        # One statement, so that two clicks cannot both win.
        claimed = session.query(AcqDraft).filter(
            AcqDraft.id == draft_id, AcqDraft.company_id == company_id,
            AcqDraft.state != ACQ_DRAFT_USED,
            or_(AcqDraft.state != ACQ_DRAFT_WRITING,
                and_(AcqDraft.state == ACQ_DRAFT_WRITING,
                     AcqDraft.updated_at < _cutoff(minutes)))
        ).update({"state": ACQ_DRAFT_WRITING, "run_id": run_id, "audit_warning": None,
                  "updated_at": datetime.utcnow()}, synchronize_session=False)
    if not claimed:
        metrics_store.finish_run(run_id, RUN_FAILED)
        raise ProductError(busy, 409)
    return run_id


def meter(run_id):
    """(a list that holds the cost in ¥ of a run, the listener that adds to it)."""
    cost = [0.0]

    def tally(name, input_tokens, output_tokens):
        cost[0] += config.cost_cny(name, input_tokens, output_tokens)
        usage.model_call(run_id, name, input_tokens, output_tokens)

    return cost, tally


def finish(draft_id, run_id, cost, draft=None, error=None, learned=None):
    """Store what a run came back with. `learned` is added to the typed-in facts: it was paid
    for, so it is kept even without a draft. A run without an error succeeded, also when it was
    not meant to write a draft."""
    try:
        # The run first: the page reads the cost as soon as the row says it is done.
        metrics_store.finish_run(run_id, RUN_FAILED if error else RUN_SUCCEEDED,
                                 total_cost_yuan=round(cost, 4))
    finally:
        with session_scope() as session:
            row = session.query(AcqDraft).filter_by(id=draft_id, run_id=run_id,
                                                    state=ACQ_DRAFT_WRITING).one_or_none()
            if row is not None:             # otherwise deleted, or given up on meanwhile
                if learned:
                    row.facts_json = write({**read(row.facts_json), **learned})
                if draft:
                    row.body, row.edited_body = write(draft), None
                row.state = ACQ_DRAFT_OPEN if row.body else ACQ_DRAFT_SAVED
                row.audit_warning, row.updated_at = error, datetime.utcnow()
