"""
work_queue.py — how many larger pieces of work one account may have running at a time
(config.work_at_once), so that one seller cannot slow the server for the others.

Larger work is what takes minutes, and models or the processor: the report team, the finance checks,
the market report, an import of old files and a product video. Whoever does such work does it inside

    with turn(company_id, KIND, ...):

which waits until fewer than that are running and nobody of the same account has waited longer. The
thread of the work does the waiting, so it starts by itself and needs no other program. Drafts of a
model, photos, answers in the chat and the figures-only checks of files are short and do not count.

Timed reports do not wait and do not count (`timed`): they were asked for at an hour, and a seller
at work in the morning should not wait for them. What bounds them is the number of schedules an
account may have (config.schedules_per_account) and the ten places of the scheduler.

A server runs four web processes, so what runs and what waits is written down in files: one ticket
per piece of work in <DATA_DIR>/work/<company id>/, whose lock its process holds until the end. A
ticket whose lock is free belongs to a process that died, and is thrown away. Every change happens
under one lock of the account. If the folder cannot be used, for example because the disk is full,
work starts at once: a broken queue must not stop it.
"""
import json
import logging
import os
import time
import uuid
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from datetime import datetime

from . import config, file_lock, metrics_store
from .acq_costs import ProductError

log = logging.getLogger("tangent")

POLL_SECONDS = 1.0              # how often a waiting piece of work looks whether it is its turn
ALIVE_SECONDS = 60              # how often it says that it is still there
WAITING, RUNNING = "waiting", "running"
# kind → what the seller calls it, and the page on which its result will be.
KINDS = {
    "report": ("经营报告", "/reports"),
    "recon": ("对账", "/cross-border"),
    "ar": ("应收账款", "/cross-border"),
    "crossborder": ("跨境财务核对", "/cross-border"),
    "cash": ("现金位置", "/cross-border"),
    "market": ("市场情报日报", "/markets"),
    "import": ("历史数据导入", "/brain"),
    "video": ("商品视频", "/studio/videos"),
}
SERVER_BUSY = ("服务器正在做另一项同类的工作，所以这一项先排队。轮到时会自动开始，"
               "可以离开这个页面，不用重新点。")
# While the account was blocked, its work came up. Shown in place of the result.
BLOCKED = "轮到这项工作时，账户是停用的，所以没有开始。请重新开始。"

_TIMED = ContextVar("tangent_timed_work", default=False)


class TooMany(ProductError):
    """The account has enough waiting already."""

    def __init__(self, waiting):
        super().__init__(f"已经有 {waiting} 项工作在排队了，所以这一项没有开始。"
                         "请等前面的做完一两项，再来开始。排队的会自动开始，不用重新点。", 409)


class Stopped(ProductError):
    """It was this work's turn, but the account may not work any more."""


@contextmanager
def timed():
    """What runs inside was started by the clock: it does not wait, and nothing waits for it."""
    token = _TIMED.set(True)
    try:
        yield
    finally:
        _TIMED.reset(token)


# ---------------------------------------------------------------------------
# Tickets
# ---------------------------------------------------------------------------
def folder(company_id):
    return os.path.join(config.data_path("DATA_DIR", "data"), "work", str(int(company_id)))


def _alone(company_id):
    """The lock of the account, or None when it is taken for unusually long."""
    return file_lock.take(file_lock.path(f"work-{int(company_id)}"), wait=20)


def _put(path, ticket):
    with open(path + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(ticket, fh)
    os.replace(path + ".tmp", path)


def _dead(path):
    """Whether the process of this ticket is gone."""
    held = file_lock.take(path + ".lock")
    if held:
        held.close()
    return held is not None


def _tickets(company_id):
    """[(path, ticket)] of all living work, the oldest first."""
    home, found = folder(company_id), []
    for name in sorted(os.listdir(home)) if os.path.isdir(home) else ():
        path = os.path.join(home, name)
        if not name.endswith(".json"):
            continue
        try:
            with open(path, encoding="utf-8") as fh:
                ticket = json.load(fh)
        except (OSError, ValueError):           # over in the meantime
            continue
        if not _dead(path):
            found.append((path, ticket))
    return found


def _clear(company_id):
    """Throw away what dead processes left. Only under the lock of the account: a new ticket has
    its lock before it can be read."""
    alive = {path for path, _ticket in _tickets(company_id)}
    home = folder(company_id)
    for name in os.listdir(home):
        path = os.path.join(home, name)
        if path not in alive and path.removesuffix(".lock") not in alive:
            _remove(path)


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


class _Place:
    """The ticket of one piece of work, from the moment it asks until it is over."""

    def __init__(self, company_id, kind, job):
        self.company_id = company_id
        self.ticket = {"kind": kind, "job": job, "state": WAITING, "held": False, "waited": False,
                       "since": datetime.utcnow().isoformat() + "Z"}
        self.lock = self.other = None
        # Without the lock (nobody keeps it for so long) it goes on: a ticket too many is no harm.
        with _alone(company_id) or nullcontext():
            home = folder(company_id)
            os.makedirs(home, exist_ok=True)
            _clear(company_id)
            last = max((int(name[:20]) for name in os.listdir(home) if name[:20].isdigit()), default=0)
            self.path = os.path.join(
                home, f"{max(time.time_ns(), last + 1):020d}-{uuid.uuid4().hex[:8]}.json")
            self.lock = file_lock.take(self.path + ".lock")
            _put(self.path, self.ticket)

    def _say(self, **new):
        if any(self.ticket[key] != value for key, value in new.items()):
            self.ticket.update(new)
            _put(self.path, self.ticket)

    def start(self, also):
        """Take a place if one is free and this is the next in line. `also` fetches what the work
        needs besides, or None: then others may go first, so that no place is kept for it. Returns
        "" when it may start, else what it waits for."""
        alone = _alone(self.company_id)
        if alone is None:
            return _why([])
        with alone:
            living = _tickets(self.company_id)
            running = [t for _path, t in living if t["state"] == RUNNING]
            if len(running) >= config.work_at_once():
                self._say(held=False, waited=True)
                return _why(running)
            first = next((path for path, t in living if t["state"] == WAITING
                          and (path == self.path or not t["held"])), self.path)
            if first != self.path:
                self._say(waited=True)
                return _why(running)
            if also:
                self.other = also()
                if self.other is None:
                    self._say(held=True, waited=True)
                    return SERVER_BUSY
            self._say(state=RUNNING, held=False)
            return ""

    def leave(self):
        _remove(self.path)
        for held in (self.other, self.lock):
            if held:
                held.close()
        _remove(self.path + ".lock")


def counts(company_id):
    """Whether work of this account can have to wait at all."""
    return bool(company_id) and config.work_at_once() is not None and not _TIMED.get()


@contextmanager
def turn(company_id, kind, *, job="", waits=None, alive=None, also=None):
    """The body runs when it is the turn of this piece of work. Yields whether it had to wait.

    `waits(text)` is called if it has to, with what to tell the seller, and again when that
    changes; `alive()` every minute while it waits. `also()` fetches something the work needs besides its place, an open file or
    None (see _Place.start); it is closed at the end. When the line cannot be used, the body runs
    although `also` gave nothing. Raises Stopped."""
    if not counts(company_id):
        yield False
        return
    place, told = None, ""
    try:
        try:
            place = _Place(company_id, kind, job)
            seen = time.monotonic()
            while reason := place.start(also):
                if waits and reason != told:
                    waits(reason)
                told = reason
                time.sleep(POLL_SECONDS)
                if alive and time.monotonic() - seen >= ALIVE_SECONDS:
                    seen = time.monotonic()
                    alive()
        except OSError:                         # the disk is full or broken
            log.exception("the waiting line of company %s cannot be used", company_id)
        if told and metrics_store.company_is_blocked(company_id):
            raise Stopped(BLOCKED)
        yield bool(told)
    finally:
        if place:
            place.leave()


def _why(running):
    """What a waiting piece of work waits for, in words for the seller."""
    going = [KINDS[t["kind"]][0] for t in running]
    return (f"正在排队：同一个账户最多同时做 {config.work_at_once()} 项较大的工作，"
            f"现在在做的是{'、'.join(going) or '前面的工作'}。前面的做完一项，这一项就会自动开始。"
            "可以离开这个页面，不用重新点。")


# ---------------------------------------------------------------------------
# For the pages
# ---------------------------------------------------------------------------
def ask(company_id):
    """Before new work is begun: raises TooMany when enough of this account waits already."""
    if counts(company_id):
        waiting = sum(t["state"] == WAITING for _path, t in _tickets(company_id))
        if waiting >= config.work_waiting():
            raise TooMany(waiting)


def standing(company_id):
    """{limit, work: [...]}: what runs and what waits, in the order it will start."""
    if not counts(company_id):
        return {"limit": None, "work": []}
    return {"limit": config.work_at_once(), "work": [
        {"title": KINDS[t["kind"]][0], "page": KINDS[t["kind"]][1],
         **{key: t[key] for key in ("kind", "job", "state", "since", "waited")}}
        for _path, t in _tickets(company_id)]}


def busy(company_id):
    """Whether anything of this account runs or waits."""
    return bool(_tickets(company_id))
