"""
account_data.py — everything this install keeps about one account: a copy for the seller, and
its deletion (docs/usage-records.md).

Both go through the same two lists, so that a copy never leaves out what a deletion removes:

    `_mine`    which rows of a table belong to the account. Every table must have an answer; one
               without stops both, and tests/test_account_data.py checks that none is missing.
    `_places`  the folders and files that belong to it.

The row in `companies` stays, without its email and names. Its number is in the names of
folders, and SQLite gives the number of a deleted last row to the next account, who would then
own whatever was left there. Files in the folder of 自动收取文件 are the seller's own and are only
ever read, so they stay as well; the page says so.
"""
import json
import os
import re
import shutil
import tempfile
import zipfile
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import false, or_, select

from . import (acq_pictures, config, crypto, file_pickup, fusion_attachments, metrics_store,
               model_keys, work_queue)
from .acq_costs import ProductError
from .customers import CustomerStore
from .db import Base, session_scope
from .models import MESSAGE_UNSENT, RUN_RUNNING, Company, Run

# Kept for the whole install, with nothing in them that says whose it is: market news for all, the
# sign of life of the scheduler, and marks that something was done once, under a hash.
SHARED = ("mi_intel_pool", "scheduler_heartbeat", "workflow_tool_receipts")
SECRET = ("password_hash", "session_token", "code_hash", "token_hash")      # never in the copy
RUNNING_HOURS = 3               # a run that began earlier was cut off by a restart
_NAME = re.compile(r"[A-Za-z0-9_-]{4,80}")
_NOT_A_JOB = ("cbsched", "import_jobs", "model_keys", "model_overrides")
UNREADABLE = "（这段内容无法解密）"
README = """这份文件是你的账号在本站保存的全部数据，导出时间 {now}（UTC）。

data/      数据库里属于你的记录，每张表一个文件（JSON）。加密保存的内容已经解密。
           usage_*.json 和 sales_totals.json 是「使用记录」。
files/     你上传的文件、生成的报告、商品照片和视频、对话附件。

不包含：你的密码（我们只有无法还原的摘要）和模型密钥（请到模型平台查看或更换）。
{folder}"""
FOLDER = "「自动收取文件」的文件夹是你自己的，程序只读取，所以不在这里。\n"


# ---------------------------------------------------------------------------
# Whose is it
# ---------------------------------------------------------------------------
def _mine(table, account, company_id):
    """The condition for the account's rows of a table, or None for a shared table."""
    if table.name in SHARED:
        return None
    if table.name == "accounts":
        return table.c.id == account["id"]
    if table.name == "companies":
        return table.c.id == company_id
    if table.name == "phone_codes":
        return table.c.phone == account["phone"] if account.get("phone") else false()
    if table.name == "account_links" and account.get("email"):      # an invitation nobody used
        return or_(table.c.email == account["email"],               # knows only the address
                   table.c.account_id == str(account["id"]))
    found = []
    if "company_id" in table.c:
        found.append(table.c.company_id == company_id)
    if "account_id" in table.c:
        found.append(table.c.account_id == str(account["id"]))
    if not found:                           # by the row it belongs to, such as a message
        for key in table.foreign_keys:
            of = _mine(key.column.table, account, company_id)
            if of is not None:
                found.append(key.parent.in_(select(key.column).where(of)))
    if not found:
        raise LookupError(f"no owner is known for table '{table.name}'")
    return or_(*found)


def _tables(account, company_id):
    """[(table, condition)], a row before the rows that refer to it."""
    return [(t, mine) for t in Base.metadata.sorted_tables
            if (mine := _mine(t, account, company_id)) is not None]


def _json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


_OWNER = re.compile(rb'\n  "owner_account_id": "([^"\\]*)"')      # as memory.SharedMemory writes it
_OWNERS = {}                    # {path: (time, size, whose)}: a snapshot is read once per process


def _owner(entry, key="owner_account_id"):
    """Whose snapshot this is, or None. Only the one line is looked for: the uploaded text in it can
    be long, and everybody's snapshots lie in the same folder."""
    try:
        at = entry.stat()
        seen = _OWNERS.get(entry.path)
        if seen and seen[:2] == (at.st_mtime_ns, at.st_size):
            return seen[2]
        with open(entry.path, "rb") as fh:
            data = fh.read()
    except OSError:
        return None
    found = _OWNER.search(data) if key == "owner_account_id" else None
    whose = (found.group(1).decode() if found
             else _json(entry.path).get(key) if key.encode() in data else None)
    _OWNERS[entry.path] = (at.st_mtime_ns, at.st_size, whose)
    return whose


def _entries(folder):
    try:
        with os.scandir(folder) as found:
            return sorted((e for e in found if e.name.endswith(".json")), key=lambda e: e.name)
    except OSError:
        return []


def _jobs(account_id, company_id):
    """The ids of the account's runs that have files: of the database, and of the snapshots
    on disk. A snapshot says whose it is; the number of a company alone is not enough, because
    the numbers start again when the database is replaced."""
    with session_scope() as session:
        found = {path for path, in session.query(Run.report_path).filter_by(company_id=company_id)}
    found.update(e.name[:-len(".json")] for e in _entries(config.data_path("MEMORY_DIR", "memory_store"))
                 if _owner(e) == account_id)
    return sorted(j for j in found if j and _NAME.fullmatch(j) and j not in _NOT_A_JOB)


def storage_state(company_id):
    """Where storage.py keeps how much room the account takes, and the limit the owner gave it."""
    return os.path.join(metrics_store.DATA_DIR, "storage", f"{int(company_id)}.json")


def _places(account_id, company_id):
    """[(its name in the copy, path)] of every folder and file, whether it exists or not."""
    number = str(int(company_id))
    if not _NAME.fullmatch(str(account_id)):
        raise ValueError("not the id of an account")
    uploads = config.data_path("UPLOAD_DIR", "uploads")
    outputs = config.data_path("OUTPUT_DIR", "outputs")
    memory = config.data_path("MEMORY_DIR", "memory_store")
    out = [("uploads", metrics_store.company_uploads_dir(number)),
           ("reports", metrics_store.company_reports_dir(number)),
           ("logo", os.path.join(metrics_store.DATA_DIR, "branding", number)),
           ("pictures", acq_pictures.folder(company_id)),
           ("scheduled", os.path.join(uploads, "cbsched", number)),
           ("fusion", os.path.join(fusion_attachments._attachments_root(), str(account_id))),
           ("folder.json", file_pickup._state_path(company_id)),
           ("storage.json", storage_state(company_id)),
           ("work", work_queue.folder(company_id))]
    for job in _jobs(account_id, company_id):
        out += [(f"runs/{job}/uploads", os.path.join(uploads, job)),
                (f"runs/{job}/files", os.path.join(outputs, job)),
                (f"runs/{job}/files", os.path.join(memory, job + "_files")),
                (f"runs/{job}/run.json", os.path.join(memory, job + ".json"))]
    out += [(f"imports/{e.name}", e.path) for e in _entries(os.path.join(uploads, "import_jobs"))
            if _owner(e, "customer_id") == account_id]
    return out


# ---------------------------------------------------------------------------
# A copy for the seller
# ---------------------------------------------------------------------------
def _plain(value):
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, str):
        plain = crypto.decrypt_string_strict(value)
        return UNREADABLE if plain is None else plain
    return value


def _files(path):
    if os.path.isfile(path):
        yield "", path
    for folder, _dirs, names in os.walk(path):
        for name in names:
            full = os.path.join(folder, name)
            if not os.path.islink(full):
                yield "/" + os.path.relpath(full, path).replace(os.sep, "/"), full


def export(account, company_id):
    """An open temporary ZIP file with everything, at its start. The caller closes it."""
    out = tempfile.TemporaryFile()
    try:
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as packed, session_scope() as session:
            packed.writestr("README.txt", README.format(
                folder=FOLDER if file_pickup.offered(company_id) else "",
                now=datetime.utcnow().strftime("%Y-%m-%d %H:%M")))
            for table, mine in _tables(account, company_id):
                rows = [{k: _plain(v) for k, v in row._mapping.items() if k not in SECRET}
                        for row in session.execute(
                            select(table).where(mine).order_by(*table.primary_key.columns))]
                if table.name == "support_messages":        # not before the owner sends it
                    rows = [row for row in rows if row["page"] != MESSAGE_UNSENT]
                if rows:
                    packed.writestr(f"data/{table.name}.json",
                                    json.dumps(rows, ensure_ascii=False, indent=1))
            for name, path in _places(account["id"], company_id):
                for inside, full in _files(path):
                    packed.writestr(f"files/{name}{inside}", crypto.read_plaintext(full))
        out.seek(0)
        return out
    except BaseException:
        out.close()
        raise


# ---------------------------------------------------------------------------
# Deleting the account
# ---------------------------------------------------------------------------
def delete(account, company_id):
    """Delete the account with everything it owns, for good. Returns the paths that could not be
    removed. Raises ProductError when it may not be deleted now."""
    if account["id"] == CustomerStore().owner_id():
        raise ProductError("这是站点所有者的账户，不能在这里删除。", 403)
    with session_scope() as session:
        if session.query(Run.id).filter(
                Run.company_id == company_id, Run.status == RUN_RUNNING,
                Run.started_at > datetime.utcnow() - timedelta(hours=RUNNING_HOURS)
        ).first() or work_queue.busy(company_id):
            raise ProductError("还有工作在进行。请等它完成，再删除账户。", 409)
    # Both lists are made first: afterwards nothing says any more what belonged to the account.
    paths = [path for _name, path in _places(account["id"], company_id)]
    paths += model_keys.files(company_id)
    with session_scope() as session:
        for table, mine in reversed(_tables(account, company_id)):
            if table.name != Company.__tablename__:
                session.execute(table.delete().where(mine))
        company = session.get(Company, company_id)
        company.account_email = f"deleted:{company_id}"
        company.company_name = company.industry = None
    return [path for path in paths if not _remove(path)]


def _remove(path):
    """Whether nothing is left at `path`. A link is removed, never what it points to."""
    try:
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path)
        elif os.path.lexists(path):
            os.remove(path)
    except OSError:
        pass
    return not os.path.lexists(path)
