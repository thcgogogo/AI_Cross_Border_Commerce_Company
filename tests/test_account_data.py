"""
test_account_data.py — 我的数据 (docs/usage-records.md): a copy of everything, and its deletion.

  - Every table is either the account's (and goes with it) or named as shared by all; every
    folder that is named after an account goes too. A new table that fits neither fails here.
  - The copy holds the seller's own rows and files, readable also when they are encrypted, and
    no password, session or model key, and nothing of another account.
  - Deleting needs the password, waits for running work, is not for the owner's account, leaves
    other accounts and the watched folder alone, and never frees the number of the account.

Network-free. Run from the project root:

    .venv/bin/python -m pytest tests/test_account_data.py -v
"""
import io
import json
import os
import sys
import zipfile
from datetime import date, datetime, timedelta

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import Boolean, Date, DateTime, Enum, Float, Integer, Numeric, func, select

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import (account_data, acq_pictures, config, crypto, db, file_pickup,  # noqa: E402
                        fusion_attachments, metrics_store, model_keys)
from agent_team.db import Base  # noqa: E402
from agent_team.memory import SharedMemory  # noqa: E402
from agent_team.models import Company, Run  # noqa: E402
from tests.test_usage_records import SECRET, sign_up, site  # noqa: E402, F401

TABLES = Base.metadata.sorted_tables
OWNED = [t for t in TABLES if t.name not in account_data.SHARED]


@pytest.fixture
def two(site):
    """The owner and a second seller, each with a row in every table and a file in every place."""
    owner, other = sign_up("a@example.com"), sign_up("b@example.com")
    for email, mark in (("a@example.com", "first"), ("b@example.com", SECRET)):
        _fill(email, mark)
    return owner, other


def _account(email):
    return {**app.CUSTOMERS.find_by_email(email), "phone": _phone(email)}


def _phone(email):
    return "1380000" + str(ord(email[0]))


def _value(column, mark, n):
    kind = column.type
    if isinstance(kind, Enum):
        return kind.enums[0]
    if isinstance(kind, Boolean):
        return False
    if isinstance(kind, DateTime):
        return datetime(2026, 6, 1)
    if isinstance(kind, Date):
        return date(2026, 6, 1)
    if isinstance(kind, (Integer, Numeric, Float)):
        return n
    text = f"{mark}-{column.name}"
    return text[:kind.length] if getattr(kind, "length", None) else crypto.encrypt_string(text)


def _fill(email, mark):
    """One row in every table for the account, made from the columns, and files everywhere."""
    account = app.CUSTOMERS.find_by_email(email)
    company = metrics_store.get_or_create_company(email)
    made = {"companies": company, "accounts": account["id"]}
    with db.session_scope() as s:
        s.execute(Base.metadata.tables["accounts"].update().where(
            Base.metadata.tables["accounts"].c.id == account["id"]).values(phone=_phone(email)))
        for n, table in enumerate(TABLES, 1):
            if table.name in made:
                continue
            row = {}
            for c in table.columns:
                parents = [k.column.table.name for k in c.foreign_keys]
                if c.name == "id" and isinstance(c.type, Integer):
                    continue
                if parents:
                    row[c.name] = made.get(parents[0])
                elif c.name == "company_id":
                    row[c.name] = company
                elif c.name == "account_id":
                    row[c.name] = account["id"]
                elif c.name == "phone":
                    row[c.name] = _phone(email)
                else:
                    row[c.name] = _value(c, mark, 900 + n + company)
            if table.name == "runs":
                row.update(status="succeeded", report_path=f"job-{mark}")
            made[table.name] = s.execute(table.insert().values(**row)).inserted_primary_key[0]
    for _name, path in account_data._places(account["id"], company):
        if os.path.splitext(path)[1] != ".json":
            os.makedirs(path, exist_ok=True)
            path = os.path.join(path, "file.txt")
        elif os.path.exists(path):
            continue
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(crypto.encrypt_bytes(f"file of {mark}".encode()))
    SharedMemory(f"snap-{mark}", store_dir=config.data_path("MEMORY_DIR", ""), goal=mark,
                 owner_account_id=account["id"])
    folder = file_pickup.folder(company)
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "mine.csv"), "w", encoding="utf-8") as fh:
        fh.write(mark)
    model_keys._store(email, "qwen", "cn", f"sk-key-of-{mark}", True)


def _rows(email, company, tables=OWNED):
    """{table: how many rows belong to the account}."""
    account = _account(email) if app.CUSTOMERS.find_by_email(email) else None
    with db.session_scope() as s:
        return {t.name: s.execute(select(func.count()).select_from(t).where(
            account_data._mine(t, account, company))).scalar() for t in tables}


def _tree(root):
    return sorted(os.path.relpath(os.path.join(folder, n), root)
                  for folder, _d, names in os.walk(root) for n in names)


def _copy(client):
    r = client.get("/api/account/export")
    assert r.status_code == 200, r.get_data()[:200]
    packed = zipfile.ZipFile(io.BytesIO(r.get_data()))
    return {n: packed.read(n).decode() for n in packed.namelist()}


def _delete(client, password="password1", status=200):
    r = client.post("/api/account/delete", json={"password": password})
    assert r.status_code == status, r.get_json()
    return r.get_json()


# ---- nothing is forgotten ----------------------------------------------------------------------
@pytest.mark.parametrize("table", TABLES, ids=lambda t: t.name)
def test_every_table_has_an_owner_or_is_shared(table):
    account = {"id": "cus_x", "phone": "1"}
    assert (account_data._mine(table, account, 1) is None) == (table.name in account_data.SHARED), (
        "say in agent_team/account_data.py whose the rows of this table are")


def test_a_table_without_an_owner_stops_both():
    from sqlalchemy import Column, MetaData, Table
    with pytest.raises(LookupError, match="orphans"):
        account_data._mine(Table("orphans", MetaData(), Column("id", Integer)), {"id": "x"}, 1)


# ---- the copy ----------------------------------------------------------------------------------
@pytest.mark.parametrize("keys", [False, True], ids=["plain", "encrypted"])
def test_the_copy_is_whole_readable_and_only_the_sellers_own(site, monkeypatch, keys):
    if keys:
        monkeypatch.setenv("FERNET_KEYS", Fernet.generate_key().decode())
    client = sign_up("a@example.com")
    sign_up("b@example.com")
    _fill("a@example.com", "first")
    _fill("b@example.com", SECRET)
    copy = _copy(client)
    whole = "\n".join(copy.values())
    assert {f"data/{t.name}.json" for t in OWNED} <= set(copy)
    assert SECRET not in whole + "".join(copy) and "gAAAA" not in whole
    assert json.loads(copy["data/accounts.json"])[0]["email"] == "a@example.com"
    for place in ("uploads", "reports", "logo", "pictures", "scheduled", "fusion",
                  "runs/job-first/uploads", "runs/job-first/files"):
        assert copy[f"files/{place}/file.txt"] == "file of first", place
    assert "files/runs/snap-first/run.json" in copy
    assert "模型密钥" in copy["README.txt"] and "sk-key-of" not in whole
    account = json.loads(copy["data/accounts.json"])[0]
    assert not {"password_hash", "session_token"} & set(account)
    assert "code_hash" not in json.loads(copy["data/phone_codes.json"])[0]


def test_what_cannot_be_decrypted_is_named_and_not_shown_as_nonsense(site, monkeypatch):
    monkeypatch.setenv("FERNET_KEYS", Fernet.generate_key().decode())
    client = sign_up("a@example.com")
    _fill("a@example.com", "first")
    monkeypatch.setenv("FERNET_KEYS", Fernet.generate_key().decode())
    assert account_data.UNREADABLE in _copy(client)["data/fusion_messages.json"]


def test_a_new_account_gets_a_copy_too(site):
    copy = _copy(sign_up("a@example.com", None))
    assert set(copy) == {"README.txt", "data/accounts.json", "data/companies.json"}


# ---- the end -----------------------------------------------------------------------------------
def test_everything_of_the_account_goes_and_nothing_of_the_other(two, site):
    owner, other = two
    mine, yours = (metrics_store.get_or_create_company(e) for e in ("a@example.com", "b@example.com"))
    account, paths = _account("b@example.com"), account_data._places(
        app.CUSTOMERS.find_by_email("b@example.com")["id"], yours)
    before, files = _rows("a@example.com", mine), _tree(site)
    assert all(before.values()) and all(_rows("b@example.com", yours).values())
    assert {n for n, p in paths if os.path.exists(p)} >= {
        "uploads", "reports", "logo", "pictures", "scheduled", "fusion", "folder.json",
        f"runs/job-{SECRET}/uploads", f"runs/job-{SECRET}/files", f"runs/snap-{SECRET}/run.json"}

    assert _delete(other) == {"ok": True, "left": 0}
    with db.session_scope() as s:
        left = {t.name: s.execute(select(func.count()).select_from(t).where(
            account_data._mine(t, account, yours))).scalar() for t in OWNED}
        assert {name for name, n in left.items() if n} == {"companies"}
        company = s.get(Company, yours)
        assert (company.account_email, company.company_name, company.industry) == (
            f"deleted:{yours}", None, None)
        shared = " ".join(str(tuple(r)) for t in OWNED for r in s.execute(select(t)))
    assert SECRET not in shared and "b@example.com" not in shared
    assert _rows("a@example.com", mine) == before
    assert not any(os.path.exists(p) for _n, p in paths)
    # What is left on disk is the other account's, and the folder that is the seller's own.
    gone = set(files) - set(_tree(site))
    assert gone and not any("first" in f for f in gone)
    with open(os.path.join(file_pickup.folder(yours), "mine.csv"), encoding="utf-8") as fh:
        assert fh.read() == SECRET
    assert model_keys.of(mine) and not model_keys.files(yours)
    assert other.get("/api/me").get_json()["customer"] is None
    assert owner.get("/api/me").get_json()["customer"]


def test_the_number_of_a_deleted_account_is_never_given_again(two):
    _owner, other = two
    yours = metrics_store.get_or_create_company("b@example.com")
    _delete(other)
    sign_up("c@example.com")
    assert metrics_store.get_or_create_company("c@example.com") > yours
    again = sign_up("b@example.com")                # the same person starts from nothing
    assert metrics_store.get_or_create_company("b@example.com") > yours
    assert SECRET not in again.get("/api/reports").get_data(as_text=True)


@pytest.mark.parametrize("password", ["wrong", "", None, 5], ids=["wrong", "blank", "none", "number"])
def test_without_the_password_nothing_happens(two, password):
    yours = metrics_store.get_or_create_company("b@example.com")
    before = _rows("b@example.com", yours)
    assert _delete(two[1], password, 403)["code"] == "wrong_password"
    assert _rows("b@example.com", yours) == before
    assert app.app.test_client().post("/api/account/delete", json={}).status_code == 401


def test_the_owners_account_stays(two):
    mine = metrics_store.get_or_create_company("a@example.com")
    before = _rows("a@example.com", mine)
    _delete(two[0], status=403)
    assert _rows("a@example.com", mine) == before


def test_running_work_is_waited_for_and_a_dead_run_is_not(two):
    yours = metrics_store.get_or_create_company("b@example.com")
    run = metrics_store.create_run(yours, "x")
    _delete(two[1], status=409)
    with db.session_scope() as s:
        s.get(Run, run).started_at = datetime.utcnow() - timedelta(hours=account_data.RUNNING_HOURS + 1)
    _delete(two[1])


def test_a_file_that_stays_is_said(two, monkeypatch):
    yours = metrics_store.get_or_create_company("b@example.com")
    stuck = acq_pictures.folder(yours)
    remove = account_data._remove
    monkeypatch.setattr(account_data, "_remove", lambda p: False if p == stuck else remove(p))
    assert _delete(two[1])["left"] == 1


def test_a_link_goes_without_what_it_points_to(site, tmp_path):
    treasure = tmp_path / "treasure"
    treasure.mkdir()
    (treasure / "keep.txt").write_text("keep")
    link = tmp_path / "link"
    link.symlink_to(treasure, target_is_directory=True)
    assert account_data._remove(str(link)) and (treasure / "keep.txt").exists()


def test_no_path_is_built_from_a_strange_id(site):
    for strange in ("../..", "a/b", "", ".."):
        with pytest.raises(ValueError):
            account_data._places(strange, 1)
    with db.session_scope() as s:
        s.add(Company(id=77, account_email="x@example.com"))
        s.add_all(Run(company_id=77, report_path=p) for p in ("../up", "cbsched", "import_jobs", "ok-12"))
    assert account_data._jobs("cus_x", 77) == ["ok-12"]


def test_a_snapshot_of_an_earlier_database_is_not_taken_by_its_number(two):
    """The numbers of companies start again with a new database; the id of an account does not."""
    yours = metrics_store.get_or_create_company("b@example.com")
    folder = config.data_path("MEMORY_DIR", "")
    with open(os.path.join(folder, "older-run.json"), "w", encoding="utf-8") as fh:
        json.dump({"company_id": yours, "owner_account_id": "cus_before"}, fh)
    _delete(two[1])
    assert os.path.exists(os.path.join(folder, "older-run.json"))


def test_attachments_are_where_the_deletion_looks():
    assert fusion_attachments._attachments_root().endswith("fusion_attachments")
