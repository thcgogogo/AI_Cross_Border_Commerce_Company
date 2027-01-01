"""
agent_store.py — the goals given to the agent, and what it spent on each day (agent_goals,
agent_days). Everything about a goal is in its row and nothing in the memory of a process, so it
waits for an answer over a restart, and whichever process gets the answer goes on with it.

  - Every change of a row names the version it was made from. So of two clicks, of a click and the
    agent, or of two processes, only the first one counts; the others read the row again.
  - Only one goal of an account is worked on at a time. Whoever works holds `lock`, a lock on a
    file that ends with its process. A row that says "working" while the lock is free was cut off
    by a restart: `cut_off` turns it into a pause.
  - A model call is booked at the most it can cost before it leaves (`book`) and corrected when
    the answer is there (`settle`). Both limits are in the same statement that books.

What was typed, found and written is encrypted when the install has keys (crypto.py).
"""
from datetime import datetime, timedelta

from sqlalchemy.exc import IntegrityError

from . import acq_costs, acq_drafts, file_lock, metrics_store
from .acq_costs import ProductError
from .db import session_scope
from .models import (AGENT_DONE, AGENT_FAILED, AGENT_PAUSED, AGENT_STOPPED, AGENT_WAITING,
                     AGENT_WORKING, AgentDay, AgentGoal)
from .operator_items import _business_date, business_today

MICROS = 1_000_000                      # a US dollar
OVER = (AGENT_DONE, AGENT_STOPPED, AGENT_FAILED)
AGENT, MANUAL = "agent", "manual"       # the switch
GONE = "这件事已经不在了，请刷新页面。"
CHANGED = "这件事刚刚有了变化，请看一下最新的情况再点。"
BUSY = "程序正在做另一件事。请等它做完，或者先让它停下。"
RESTART = "restart"


def rules():
    return acq_costs.load_yaml("agent")


# ---------------------------------------------------------------------------
# A goal
# ---------------------------------------------------------------------------
class Goal:
    """One row as plain values. `record` is what the page shows, `memory` what the agent needs."""

    def __init__(self, row):
        self.id, self.company_id, self.account_id = row.id, row.company_id, row.account_id
        self.state, self.version, self.cost = row.state, row.version, row.cost_micros
        self.created_at, self.updated_at = row.created_at, row.updated_at
        self.finished_at = row.finished_at
        self.readable = True
        try:
            self.goal = acq_drafts.read(row.goal) or ""
            self.record, self.memory = acq_drafts.read(row.record), acq_drafts.read(row.memory)
        except Exception:  # noqa: BLE001 — the encryption key changed; it can still be deleted
            self.goal = None
        if not self.goal or not self.record or self.memory is None:
            self.readable, self.goal = False, "（这段内容无法解密）"
            self.record, self.memory = {"steps": []}, {}


def _find(session, company_id, goal_id):
    return session.query(AgentGoal).filter_by(id=goal_id, company_id=company_id)


def load(company_id, goal_id):
    with session_scope() as session:
        row = _find(session, company_id, goal_id).one_or_none()
        if row is None:
            raise ProductError(GONE, 404)
        return Goal(row)


def create(company_id, account_id, goal, record, memory):
    """A new goal that is being worked on. The caller holds `lock`."""
    now = datetime.utcnow()
    with session_scope() as session:
        row = AgentGoal(company_id=company_id, account_id=str(account_id), state=AGENT_WORKING,
                        version=0, cost_micros=0, goal=acq_drafts.write(goal),
                        record=acq_drafts.write(record), memory=acq_drafts.write(memory),
                        created_at=now, updated_at=now)
        session.add(row)
        session.flush()
        return Goal(row)


def save(g, state=None):
    """Store `g` with everything that was changed in it, and a new state. False when somebody else
    changed the row since `g` was read: then nothing is stored."""
    now, new = datetime.utcnow(), state or g.state
    with session_scope() as session:
        done = session.query(AgentGoal).filter_by(
            id=g.id, company_id=g.company_id, version=g.version, state=g.state).update(
            {"state": new, "version": g.version + 1, "record": acq_drafts.write(g.record),
             "memory": acq_drafts.write(g.memory), "updated_at": now,
             "finished_at": now if new in OVER else None}, synchronize_session=False)
    if done:
        g.version, g.state, g.updated_at = g.version + 1, new, now
    return bool(done)


def update(company_id, goal_id, change):
    """Read the goal, let `change` alter it and store it; again when somebody was faster. `change`
    returns the new state (None: it stays), or raises. Returns the goal."""
    for _ in range(20):
        g = load(company_id, goal_id)
        if save(g, change(g)):
            return g
    raise ProductError(CHANGED, 409)


def delete(company_id, goal_id):
    with session_scope() as session:
        found = _find(session, company_id, goal_id)
        if not found.filter(AgentGoal.state != AGENT_WORKING).delete(synchronize_session=False):
            raise ProductError("程序还在做这件事，请先让它停下。" if found.first() else GONE,
                               409 if found.first() else 404)


def newest(company_id, most):
    with session_scope() as session:
        return [Goal(r) for r in session.query(AgentGoal).filter_by(company_id=company_id)
                .order_by(AgentGoal.id.desc()).limit(most)]


def current(company_id, *states):
    """The goals in one of these states, the newest first."""
    with session_scope() as session:
        return [Goal(r) for r in session.query(AgentGoal).filter(
            AgentGoal.company_id == company_id, AgentGoal.state.in_(states))
            .order_by(AgentGoal.id.desc())]


def earlier(company_id, hours):
    """The goal this one may follow on: the last one, when it ended a short time ago."""
    with session_scope() as session:
        row = session.query(AgentGoal).filter(
            AgentGoal.company_id == company_id, AgentGoal.state.in_(OVER),
            AgentGoal.finished_at > datetime.utcnow() - timedelta(hours=hours)).order_by(
            AgentGoal.finished_at.desc()).first()
        g = Goal(row) if row else None
    return g if g and g.readable else None


# ---------------------------------------------------------------------------
# One at a time, and what a restart cut off
# ---------------------------------------------------------------------------
def lock(company_id, wait=2.0):
    """An open file while nobody works for this account, else ProductError. Closing it ends it."""
    held = file_lock.take(file_lock.path(f"agent-{int(company_id)}"), wait)
    if held is None:
        raise ProductError(BUSY, 409)
    return held


def _cut(g):
    if g.state != AGENT_WORKING:
        raise ProductError(CHANGED, 409)
    g.record["why"], g.record["doing"] = RESTART, None
    return AGENT_PAUSED


def cut_off(company_id):
    """Pause the goals whose process is gone. Returns their ids."""
    with session_scope() as session:
        ids = [i for (i,) in session.query(AgentGoal.id).filter_by(company_id=company_id,
                                                                   state=AGENT_WORKING)]
    if not ids:
        return []
    held = file_lock.take(file_lock.path(f"agent-{int(company_id)}"))
    if held is None:
        return []                           # somebody is at work
    with held:
        out = []
        for goal_id in ids:
            try:
                update(company_id, goal_id, _cut)
                out.append(goal_id)
            except ProductError:
                pass                        # it ended in between
        return out


def cut_off_everywhere():
    """The same for every account (owner_watch.patrol). Returns how many goals it paused."""
    with session_scope() as session:
        companies = {c for (c,) in session.query(AgentGoal.company_id).filter_by(
            state=AGENT_WORKING).distinct()}
    return sum(len(cut_off(c)) for c in companies)


# ---------------------------------------------------------------------------
# The seller's settings
# ---------------------------------------------------------------------------
def settings(company_id):
    """{mode, limit}: the switch, and the US dollars of a day."""
    kept = metrics_store.get_profile(company_id).get("agent")
    kept, r = kept if isinstance(kept, dict) else {}, rules()["rules"]
    limit = kept.get("limit")
    fine = isinstance(limit, (int, float)) and not isinstance(limit, bool) and 0 <= limit <= r["day_most"]
    return {"mode": MANUAL if kept.get("mode") == MANUAL else AGENT,
            "limit": float(limit) if fine else float(r["day_limit"])}


def save_settings(company_id, mode=None, limit=None):
    now, most = settings(company_id), rules()["rules"]["day_most"]
    if mode is not None:
        if mode not in (AGENT, MANUAL):
            raise ProductError("请选择代理或手动。")
        now["mode"] = mode
    if limit is not None:
        value = acq_costs.plain_number(acq_costs.as_text(limit))
        if value is None or not 0 <= value <= most or value != round(value, 2):
            raise ProductError(f"每天的上限要填 0 到 {most} 之间的美元数，最多两位小数。")
        now["limit"] = float(value)
    metrics_store.merge_profile(company_id, {"agent": now})
    return now


# ---------------------------------------------------------------------------
# Money
# ---------------------------------------------------------------------------
def spent(company_id, day=None):
    """What the agent of this account has spent today, in millionths of a dollar."""
    with session_scope() as session:
        row = session.query(AgentDay.spent_micros).filter_by(
            company_id=company_id, day=day or business_today()).first()
        return row[0] if row else 0


def _open_day(company_id, day):
    try:
        with session_scope() as session:
            if not session.query(AgentDay.id).filter_by(company_id=company_id, day=day).first():
                session.add(AgentDay(company_id=company_id, day=day, spent_micros=0))
    except IntegrityError:                  # another process was faster
        pass


class NoRoom(Exception):
    """A call may not leave. `why`: goal (its own limit), day, or gone (stopped, paused)."""

    def __init__(self, why):
        super().__init__(why)
        self.why = why


def book(g, micros, goal_limit, day_limit):
    """Count `micros` as spent before the call that may cost them, or raise NoRoom. Returns the day
    it was booked on. A goal that was stopped or paused since books nothing."""
    day = business_today()
    _open_day(g.company_id, day)
    with session_scope() as session:
        mine = session.query(AgentGoal).filter_by(id=g.id, state=AGENT_WORKING, version=g.version)
        if not mine.filter(AgentGoal.cost_micros + micros <= goal_limit).update(
                {"cost_micros": AgentGoal.cost_micros + micros}, synchronize_session=False):
            raise NoRoom("goal" if mine.first() else "gone")
        if not session.query(AgentDay).filter(
                AgentDay.company_id == g.company_id, AgentDay.day == day,
                AgentDay.spent_micros + micros <= day_limit).update(
                {"spent_micros": AgentDay.spent_micros + micros}, synchronize_session=False):
            raise NoRoom("day")             # the whole booking is taken back
    g.cost += micros
    return day


def settle(g, day, booked, real):
    """Replace what was booked by what the call really cost."""
    change = real - booked
    if not change:
        return
    with session_scope() as session:
        session.query(AgentGoal).filter_by(id=g.id).update(
            {"cost_micros": AgentGoal.cost_micros + change}, synchronize_session=False)
        session.query(AgentDay).filter_by(company_id=g.company_id, day=day).update(
            {"spent_micros": AgentDay.spent_micros + change}, synchronize_session=False)
    g.cost += change


def dated(when):
    return _business_date(when).isoformat() if when else None
