"""
test_migration_0026.py — the four tables of 使用记录 on an install that has data.

  - 0025 → 0026 adds the tables and leaves every row alone; nobody is recorded after it.
  - 0026 → 0025 takes them away again, and a second upgrade ends the same.
  - An older SQLite file that the app opens without Alembic gets the same columns.

Network-free: Alembic runs in a subprocess against temp SQLite files.

    .venv/bin/python -m pytest tests/test_migration_0026.py -v
"""
import os
import sqlite3
import sys

import pytest
import sqlalchemy as sa

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from agent_team import db, usage  # noqa: E402
from tests.test_migration_0020 import _alembic  # noqa: E402

TABLES = ("usage_choices", "usage_events", "usage_model_calls", "sales_totals")


@pytest.fixture
def older(tmp_path):
    """A database of the version before, with one account."""
    path = str(tmp_path / "brain.db")
    done = _alembic(path, "upgrade", "0025_discover")
    assert done.returncode == 0, done.stderr
    conn = sqlite3.connect(path)
    for table in TABLES:            # the first migration builds whatever the models have today
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.execute("INSERT INTO companies (id, account_email, company_name, created_at) "
                 "VALUES (1, 'a@example.com', 'OldCo', '2026-01-01')")
    conn.commit()
    conn.close()
    return path


def _columns(path):
    found = sa.inspect(sa.create_engine(f"sqlite:///{path}"))
    return {t: {(c["name"], str(c["type"]), c["nullable"]) for c in found.get_columns(t)}
            for t in TABLES if found.has_table(t)}


def _indexes(path):
    found = sa.inspect(sa.create_engine(f"sqlite:///{path}"))
    return {t: {i["name"] for i in found.get_indexes(t)} for t in TABLES}


def test_up_down_and_up_again(older):
    assert not _columns(older)
    for command, there in (("upgrade", True), ("downgrade", False), ("upgrade", True)):
        done = _alembic(older, command, "0026_usage_records" if there else "0025_discover")
        assert done.returncode == 0, done.stderr
        assert set(_columns(older)) == (set(TABLES) if there else set())
        conn = sqlite3.connect(older)
        assert conn.execute("SELECT company_name FROM companies").fetchall() == [("OldCo",)]
        conn.close()


def test_the_app_builds_the_same_tables_by_itself(older, tmp_path):
    assert _alembic(older, "upgrade", "head").returncode == 0
    booted = str(tmp_path / "booted.db")
    db.init_db(booted)
    assert _columns(booted) == _columns(older)
    assert _indexes(booted) == _indexes(older)


def test_an_older_account_is_not_recorded_until_it_was_asked(older):
    db.init_db(older)
    standing = usage.standing(1)
    assert not standing["asked"] and not standing["recording"] and usage.asked() == []
