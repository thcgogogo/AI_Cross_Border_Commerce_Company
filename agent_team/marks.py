"""
marks.py — a name and a time that all processes of the app share: four web processes and the
worker of the timed jobs, also over a restart.

They are rows of `scheduler_heartbeat`, beside the sign of life of the worker, because that table
holds exactly this and a new one would need a change of the database.
"""
from sqlalchemy.exc import IntegrityError

from .db import session_scope
from .models import SchedulerHeartbeat


def _row(session, name):
    return session.query(SchedulerHeartbeat).filter(SchedulerHeartbeat.name == name)


def claim(name, now, until):
    """Whether this process may go on; no other one may before `until`. One statement decides, so
    two that ask at the same moment cannot both win."""
    with session_scope() as session:
        if _row(session, name).filter(SchedulerHeartbeat.beat_at <= now).update(
                {"beat_at": until}, synchronize_session=False):
            return True
        if _row(session, name).count():
            return False
    try:
        with session_scope() as session:
            session.add(SchedulerHeartbeat(name=name, beat_at=until))
        return True
    except IntegrityError:                  # another process was first
        return False


def get(name):
    with session_scope() as session:
        return _row(session, name).with_entities(SchedulerHeartbeat.beat_at).scalar()


def put(name, at):
    with session_scope() as session:
        if not _row(session, name).update({"beat_at": at}, synchronize_session=False):
            session.add(SchedulerHeartbeat(name=name, beat_at=at))


def no_later_than(name, at):
    """Bring a mark forward to `at`, when it is later than that."""
    with session_scope() as session:
        _row(session, name).filter(SchedulerHeartbeat.beat_at > at).update(
            {"beat_at": at}, synchronize_session=False)
