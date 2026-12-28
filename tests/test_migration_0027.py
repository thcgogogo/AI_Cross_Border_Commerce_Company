"""
test_migration_0027.py — the tables for one server with several sellers, on an install with data.

  - 0026 → 0027 adds the three tables and leaves every row alone; 0027 → 0026 takes them away
    again, and a second upgrade ends the same. An empty database gets the same tables.
  - An older SQLite file that the app opens without Alembic gets the same columns and indexes.
  - The same step for Postgres is written out without a server and creates the same tables.

Network-free: Alembic runs in a subprocess against temp SQLite files.

    .venv/bin/python -m pytest tests/test_migration_0027.py -v
"""
import importlib.util
import io
import os
import sqlite3
import sys

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from agent_team import db  # noqa: E402
from agent_team.db import Base  # noqa: E402
from tests.test_migration_0020 import _alembic  # noqa: E402

BEFORE, THIS = "0026_usage_records", "0027_account_access"
TABLES = ("account_links", "support_messages", "terms_acceptances")


@pytest.fixture
def older(tmp_path):
    """A database of the version before, with one account."""
    path = str(tmp_path / "brain.db")
    done = _alembic(path, "upgrade", BEFORE)
    assert done.returncode == 0, done.stderr
    conn = sqlite3.connect(path)
    for table in TABLES:            # the first migration builds whatever the models have today
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.execute("INSERT INTO accounts (id, name, email, password_hash, status, created_at) "
                 "VALUES ('cus_1', 'Old', 'a@example.com', 'x', 'active', '2026-01-01')")
    conn.commit()
    conn.close()
    return path


def _shape(path):
    """{table: (columns, indexes, unique columns)} of those that are there."""
    found = sa.inspect(sa.create_engine(f"sqlite:///{path}"))
    return {t: ({(c["name"], str(c["type"]), c["nullable"]) for c in found.get_columns(t)},
                {i["name"] for i in found.get_indexes(t)},
                {tuple(u["column_names"]) for u in found.get_unique_constraints(t)})
            for t in TABLES if found.has_table(t)}


def test_up_down_and_up_again(older):
    assert not _shape(older)
    for command, to, there in (("upgrade", THIS, TABLES), ("downgrade", BEFORE, ()),
                               ("upgrade", THIS, TABLES)):
        done = _alembic(older, command, to)
        assert done.returncode == 0, done.stderr
        assert set(_shape(older)) == set(there)
        conn = sqlite3.connect(older)
        assert conn.execute("SELECT id, email, status FROM accounts").fetchall() == [
            ("cus_1", "a@example.com", "active")]
        conn.close()


def test_every_way_ends_in_the_same_tables(older, tmp_path):
    empty, booted = str(tmp_path / "empty.db"), str(tmp_path / "booted.db")
    assert _alembic(older, "upgrade", "head").returncode == 0
    assert _alembic(empty, "upgrade", "head").returncode == 0
    db.init_db(booted)
    assert _shape(older) == _shape(empty) == _shape(booted)
    assert _shape(older)["account_links"][2] == {("token_hash",)}


def test_the_app_opens_an_older_file_by_itself(older):
    db.init_db(older)
    assert set(_shape(older)) == set(TABLES)
    conn = sqlite3.connect(older)
    assert conn.execute("SELECT email FROM accounts").fetchall() == [("a@example.com",)]
    conn.close()


def test_the_same_step_for_postgres(monkeypatch):
    spec = importlib.util.spec_from_file_location(
        THIS, os.path.join(ROOT, "migrations", "versions", f"{THIS}.py"))
    step = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(step)
    assert (step.revision, step.down_revision) == (THIS, BEFORE)
    out = io.StringIO()
    context = MigrationContext.configure(dialect_name="postgresql",
                                         opts={"as_sql": True, "output_buffer": out})
    monkeypatch.setattr(step.sa, "inspect", lambda bind: type("None_", (), {"has_table": lambda s, n: False})())
    with Operations.context(context):
        step.upgrade()
        step.downgrade()
    sql = out.getvalue()
    for table in TABLES:
        assert f"CREATE TABLE {table}" in sql and f"DROP TABLE {table}" in sql
        for column in Base.metadata.tables[table].columns:
            assert column.name in sql
    assert "UNIQUE (token_hash)" in sql and "id SERIAL NOT NULL" in sql
