"""
test_migration_0020.py — the hosted-SaaS schema goes, the seller's data stays.

  - migration 0020 on both legacy schemas (the SQLite file older versions built at
    boot with create_all, stamped 0006; an Alembic-built database at 0019), with
    rows in every affected table: each retired table, column and index is gone,
    the kept rows are intact, an old account still logs in and a new one signs up;
  - an empty database migrated to head matches the models (`alembic check`);
  - downgrade to 0019 recreates the structure, and upgrading again ends clean;
  - the SQLite boot path (db.init_db) cleans an old file the same way, also after
    an interrupted rebuild;
  - agent_team.db's lists equal the migration's frozen copy;
  - text defaults are written quoted, so a later table rebuild stays valid.

Network-free: Alembic runs in a subprocess against temp SQLite files.

    .venv/bin/python -m pytest tests/test_migration_0020.py -v
"""
import importlib.util
import os
import sqlite3
import subprocess
import sys

import pytest
import sqlalchemy as sa

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from agent_team import db  # noqa: E402
from agent_team.customers import CustomerStore  # noqa: E402
from agent_team.security import hash_password  # noqa: E402

FIXTURES = os.path.join(ROOT, "tests", "fixtures")
MIGRATION = os.path.join(ROOT, "migrations", "versions", "0020_oss_drop_business.py")
HEAD = "0022_private_experience"
OLD_EMAIL, OLD_PASSWORD = "old-owner@example.com", "old-password-1"


def _migration():
    spec = importlib.util.spec_from_file_location("m0020", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _alembic(path, *args):
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=ROOT, capture_output=True, text=True,
        env={**os.environ, "SKIP_DOTENV": "1", "DATABASE_URL": f"sqlite:///{path}"})


def _legacy_db(path, fixture):
    """A legacy schema with one row in each table the cleanup touches."""
    conn = sqlite3.connect(path)
    with open(os.path.join(FIXTURES, f"legacy_{fixture}.sql"), encoding="utf-8") as fh:
        conn.executescript(fh.read())
    conn.executescript(f"""
        INSERT INTO companies (id, account_email, company_name, created_at)
            VALUES (1, '{OLD_EMAIL}', 'OldCo', '2026-01-01');
        INSERT INTO accounts (id, email, name, password_hash, key_hash, balance_yuan,
                              spent_yuan, requests, status, rpm_limit, report_credits,
                              session_token, created_at)
            VALUES ('acc1', '{OLD_EMAIL}', 'Old Owner', '{hash_password(OLD_PASSWORD)}',
                    'k-hash', 88.50, 12.30, 7, 'active', 60, 2, 'tok1', '2026-01-01');
        INSERT INTO runs (id, company_id, goal_text, started_at, status, kind,
                          credit_funded, origin, device_id)
            VALUES (1, 1, '生成上周经营周报', '2026-01-02', 'succeeded', 'report',
                    1, 'device', 'dev1');
        INSERT INTO scheduled_jobs (id, company_id, name_cn, cron_expr, source_mode,
                                    budget_cny, active, created_at)
            VALUES (1, 1, '每周经营周报', '0 8 * * mon', 'latest_upload', 5.0, 0,
                    '2026-01-01');
        INSERT INTO fusion_conversations (id, account_id, title, status, model_tier,
                                          message_count, created_at, updated_at)
            VALUES (1, 'acc1', '旧对话', 'active', 'paid', 0, '2026-01-01', '2026-01-01');
        INSERT INTO orders (order_no, account_id, type, amount_yuan, provider, status,
                            refunded_yuan, created_at)
            VALUES ('o1', 'acc1', 'topup', 100, 'mock', 'paid', 0, '2026-01-01');
        INSERT INTO events (created_at, name, account_id)
            VALUES ('2026-01-01', 'page_view', 'acc1');
    """)
    conn.commit()
    conn.close()


def _schema(path):
    """(tables, {table: columns}, {table: {index: columns}}) of a SQLite file."""
    conn = sqlite3.connect(path)
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    columns = {t: {r[1] for r in conn.execute(f'PRAGMA table_info("{t}")')} for t in tables}
    indexes = {
        t: {r[1]: {c[2] for c in conn.execute(f'PRAGMA index_info("{r[1]}")')}
            for r in conn.execute(f'PRAGMA index_list("{t}")')}
        for t in tables}
    conn.close()
    return tables, columns, indexes


def _assert_retired_schema_gone(path):
    tables, columns, indexes = _schema(path)
    assert not tables & set(db.RETIRED_TABLES)
    assert not any(t.startswith("_alembic_tmp_") for t in tables)
    for table, retired in db.RETIRED_COLUMNS.items():
        assert not columns[table] & set(retired), table
        for name, cols in indexes[table].items():
            assert not cols & set(retired), name


def _assert_rows_kept(path):
    conn = sqlite3.connect(path)
    assert conn.execute("SELECT id, email, name, status, session_token FROM accounts"
                        ).fetchall() == [("acc1", OLD_EMAIL, "Old Owner", "active", "tok1")]
    assert conn.execute("SELECT id, kind, status FROM runs").fetchall() == [
        (1, "report", "succeeded")]
    assert conn.execute("SELECT name_cn, active FROM scheduled_jobs").fetchall() == [
        ("每周经营周报", 0)]
    assert conn.execute("SELECT title FROM fusion_conversations").fetchall() == [("旧对话",)]
    # The rebuilt runs table keeps a valid text default for kind.
    conn.execute("INSERT INTO runs (company_id, started_at, status) "
                 "VALUES (1, '2026-02-01', 'succeeded')")
    assert conn.execute("SELECT kind FROM runs WHERE id = 2").fetchone() == ("report",)
    conn.rollback()
    conn.close()


@pytest.fixture
def use_db():
    """Open a given SQLite file the way the app does; restore the suite's DB after."""
    previous = db.DB_PATH
    yield lambda path: db.init_db(str(path))
    db.init_db(previous)


def _assert_old_login_and_new_signup(store):
    assert store.verify_login(OLD_EMAIL, OLD_PASSWORD)["id"] == "acc1"
    assert store.verify_login(OLD_EMAIL, "wrong-password") is None
    fresh = store.create_account("New Member", "new-member@example.com", "another-password")
    assert store.verify_login("new-member@example.com", "another-password")["id"] == fresh["id"]


# ---------------------------------------------------------------------------
# 1. Migration 0020 on both legacy schemas
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("fixture", ["createall", "alembic0019"])
def test_upgrade_drops_the_retired_schema_and_keeps_accounts(tmp_path, fixture, use_db):
    path = tmp_path / f"{fixture}.db"
    _legacy_db(path, fixture)

    proc = _alembic(path, "upgrade", "head")
    assert proc.returncode == 0, proc.stderr

    _assert_retired_schema_gone(path)
    _assert_rows_kept(path)
    conn = sqlite3.connect(path)
    assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == (HEAD,)
    conn.close()
    assert _alembic(path, "check").returncode == 0

    use_db(path)
    _assert_old_login_and_new_signup(CustomerStore())


def test_empty_database_to_head_matches_the_models(tmp_path):
    path = tmp_path / "fresh.db"
    proc = _alembic(path, "upgrade", "head")
    assert proc.returncode == 0, proc.stderr
    _assert_retired_schema_gone(path)
    check = _alembic(path, "check")
    assert check.returncode == 0, check.stdout + check.stderr


def test_downgrade_to_0019_and_upgrade_again(tmp_path):
    path = tmp_path / "roundtrip.db"
    assert _alembic(path, "upgrade", "head").returncode == 0

    proc = _alembic(path, "downgrade", "0019_cash_position")
    assert proc.returncode == 0, proc.stderr
    tables, columns, indexes = _schema(path)
    assert set(db.RETIRED_TABLES) <= tables
    for table, retired in db.RETIRED_COLUMNS.items():
        assert set(retired) <= columns[table], table
    assert indexes["accounts"]["ix_accounts_key_hash"] == {"key_hash"}
    assert indexes["runs"]["ix_runs_device_id"] == {"device_id"}

    proc = _alembic(path, "upgrade", "head")
    assert proc.returncode == 0, proc.stderr
    _assert_retired_schema_gone(path)
    assert _alembic(path, "check").returncode == 0


# ---------------------------------------------------------------------------
# 2. The SQLite boot path does the same cleanup
# ---------------------------------------------------------------------------
def test_boot_cleans_an_old_sqlite_file(tmp_path, use_db):
    path = tmp_path / "old.db"
    _legacy_db(path, "createall")

    engine = use_db(path)

    assert db._retired_present(engine) == ([], {})
    _assert_retired_schema_gone(path)
    _assert_rows_kept(path)
    _assert_old_login_and_new_signup(CustomerStore())
    use_db(path)  # a second boot finds nothing to do
    assert db._retired_present(db.engine) == ([], {})


def test_boot_finishes_after_an_interrupted_rebuild(tmp_path, use_db):
    """A rebuild that stopped half-way leaves _alembic_tmp_<table> behind; the next
    boot clears it and completes."""
    path = tmp_path / "interrupted.db"
    _legacy_db(path, "createall")
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE _alembic_tmp_accounts (id VARCHAR(32) NOT NULL)")
    conn.commit()
    conn.close()

    use_db(path)

    _assert_retired_schema_gone(path)
    _assert_old_login_and_new_signup(CustomerStore())


# ---------------------------------------------------------------------------
# 3. One list, two places; text defaults stay valid
# ---------------------------------------------------------------------------
def test_db_lists_match_the_migration():
    migration = _migration()
    assert migration.RETIRED_TABLES == db.RETIRED_TABLES
    assert migration.RETIRED_COLUMNS == db.RETIRED_COLUMNS
    assert migration.down_revision == "0019_cash_position"


def test_text_defaults_are_quoted():
    engine = sa.create_engine("sqlite://")
    ddl = db._sqlite_add_column_ddl(
        sa.Column("kind", sa.String(32), nullable=False, server_default="report"), engine)
    assert ddl == "\"kind\" VARCHAR(32) NOT NULL DEFAULT 'report'"
    ddl = db._sqlite_add_column_ddl(
        sa.Column("note", sa.String(32), server_default="it's"), engine)
    assert ddl.endswith("DEFAULT 'it''s'")
    ddl = db._sqlite_add_column_ddl(
        sa.Column("n", sa.Integer(), nullable=False, server_default=sa.text("0")), engine)
    assert ddl == '"n" INTEGER NOT NULL DEFAULT 0'

    for quote in (db._quote_bare_default, _migration()._quote_bare_default):
        for raw, expected in (("report", "'report'"), ("'active'", "'active'"),
                              ("0", "0"), ("-1", "-1"), ("NULL", "NULL"),
                              ("CURRENT_TIMESTAMP", "CURRENT_TIMESTAMP"), (None, None)):
            info = {"name": "c", "default": raw}
            quote(None, None, info)
            assert info["default"] == expected, raw
