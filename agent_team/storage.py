"""
storage.py — how much room the files of one account take on this server, and its limit
(config.storage_limit_bytes), so that one seller cannot fill the disk of all.

What counts is every file that belongs to the account, from the same list as its copy and its
deletion (account_data._places). Two names of one file (a hard link) count once. The database and
the file with the model keys do not count.

What the limit stops, in one place for the whole app (app._room_for_files):

  - new files that a seller sends, whichever page they come from, and
  - a new product video, the only large file that starts with a click and without an upload.

It never stops what is running, a timed report or a check of the watched folder: their files count,
and may go over. Nothing is ever deleted by itself. The seller clears old uploads with a click
(`tidy`), and the owner can give one account another limit (`set_limit`). The owner's own account has
none.

What is taken is measured by looking at the files, which is only done when files come in, on 设置 and
after OLD_SECONDS; it is kept in a small file per account, which all processes share. Uploads that are
on their way are in it too, so many at once cannot all pass: the last one that fits may go over by
what its own files grow, not more.
"""
import json
import logging
import os
import re
import shutil
import time
import uuid

from . import account_data, config, file_lock, metrics_store, site_owner
from .account_data import storage_state
from .acq_costs import ProductError

log = logging.getLogger("tangent")

NEARLY = 0.8                    # from here on every page says that it is getting full
OLD_SECONDS = 600               # a measurement is good for ten minutes, or until the next upload
UPLOAD_SECONDS = 900            # an upload that has not ended by then was cut off
OK, NEAR, FULL = "ok", "near", "full"
# What the parts are called on the page, by the first word of their name in account_data._places.
UPLOADS, REPORTS, PICTURES, OTHER = PARTS = ("uploads", "reports", "pictures", "other")
_PART = {"uploads": UPLOADS, "scheduled": UPLOADS, "imports": UPLOADS, "reports": REPORTS,
         "pictures": PICTURES}
BUSY = "另一次上传还没有完成，请稍后再试。"
_ENDED = re.compile(rb'\n  "status": "(?:done|error)"')          # as memory.SharedMemory writes it


class Full(ProductError):
    """There is no room for these files. The text says what to do."""

    def __init__(self, used, limit, size=0):
        what = "满了" if used >= limit or not size else f"不够放这次的文件（约 {say(size)}）"
        super().__init__(f"存储空间{what}：已用 {say(used)}，上限 {say(limit)}，所以这次没有上传，也没有开始。"
                         "请到「设置」的「存储空间」清理旧文件；还不够的话，请告诉站点所有者。"
                         "看报告、下载数据和提问不受影响。", 413)


def say(size):
    """A size in words, such as 1.7 GB."""
    for unit, one in (("GB", 1024 ** 3), ("MB", 1024 ** 2)):
        if size >= one:
            return f"{size / one:.1f}".removesuffix(".0") + f" {unit}"
    return f"{max(0, round(size / 1024))} KB"


# ---------------------------------------------------------------------------
# What is kept about an account: {used, parts, at, limit, coming: {id: [bytes, until]}}
# ---------------------------------------------------------------------------
def _read(company_id):
    try:
        with open(storage_state(company_id), encoding="utf-8") as fh:
            state = json.load(fh)
    except (OSError, ValueError):
        state = None
    return state if isinstance(state, dict) else {}


def _write(company_id, state):
    path = storage_state(company_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temp = f"{path}.{uuid.uuid4().hex}.tmp"
    with open(temp, "w", encoding="utf-8") as fh:
        json.dump(state, fh)
    os.replace(temp, path)


def _alone(company_id):
    held = file_lock.take(file_lock.path(f"storage-{int(company_id)}"), wait=20)
    if held is None:
        raise ProductError(BUSY, 409)
    return held


def measure(account_id, company_id):
    """{part: bytes} from the files themselves."""
    parts, seen = dict.fromkeys(PARTS, 0), set()
    for name, path in account_data._places(account_id, company_id):
        if name == "storage.json":              # what is written down here
            continue
        first, _, rest = name.partition("/")
        part = _PART.get(first, OTHER)
        if first == "runs":
            part = UPLOADS if rest.endswith("/uploads") else REPORTS
        for _inside, full in account_data._files(path):
            try:
                at = os.stat(full)
            except OSError:                     # gone in the meantime
                continue
            if (at.st_dev, at.st_ino) not in seen:
                seen.add((at.st_dev, at.st_ino))
                parts[part] += at.st_size
    return parts


def _measured(account_id, company_id, state, oldest):
    """`state` with a measurement that is at most `oldest` seconds old."""
    age = time.time() - state.get("at", 0)
    if not 0 <= age <= oldest:
        parts = measure(account_id, company_id)
        state.update(parts=parts, used=sum(parts.values()), at=time.time())
    return state


def _limit(company_id, state):
    """The most this account may take, or None: nobody has a limit, or it is the owner's."""
    limit = config.storage_limit_bytes()
    if limit is None or site_owner.is_owner(company_id):
        return None
    return state.get("limit") or limit


def _coming(state):
    now = time.time()
    return {key: [size, until] for key, (size, until) in (state.get("coming") or {}).items()
            if until > now}


# ---------------------------------------------------------------------------
# The limit
# ---------------------------------------------------------------------------
def admit(account_id, company_id, size):
    """Keep room for `size` bytes that are about to be stored. Returns what `arrived` needs, or
    None where there is no limit. Raises Full."""
    if _limit(company_id, {}) is None:
        return None
    with _alone(company_id):
        state = _read(company_id)
        limit = _limit(company_id, state)
        coming = _coming(state)
        waiting = sum(size for size, _until in coming.values())
        # A look at the files is only spent when the last one is old, or says no.
        for oldest in (OLD_SECONDS, 0):
            used = _measured(account_id, company_id, state, oldest)["used"] + waiting
            fits = used < limit and used + size <= limit
            if fits:
                break
        key = uuid.uuid4().hex
        state["coming"] = {**coming, **({key: [size, time.time() + UPLOAD_SECONDS]} if fits else {})}
        _write(company_id, state)
    if not fits:
        raise Full(used, limit, size)
    return key


def arrived(company_id, key):
    """The request that `admit` let in is over: whatever it stored is measured next time."""
    with _alone(company_id):
        state = _read(company_id)
        state.update(coming={k: v for k, v in _coming(state).items() if k != key}, at=0)
        _write(company_id, state)


def standing(account_id, company_id, oldest=OLD_SECONDS):
    """{used, limit, state, parts} for the pages. `limit` is None where there is none."""
    with _alone(company_id):
        state = _read(company_id)
        before = state.get("at")
        limit, used = _limit(company_id, state), _measured(
            account_id, company_id, state, oldest)["used"]
        if state["at"] != before:
            _write(company_id, state)
    how = OK if limit is None or used < limit * NEARLY else NEAR if used < limit else FULL
    return {"used": used, "limit": limit, "state": how, "parts": state["parts"]}


def set_limit(company_id, size):
    """The owner gives one account a limit of its own, in bytes. None: the same as all others."""
    with _alone(company_id):
        state = _read(company_id)
        state.pop("limit", None)
        if size:
            state["limit"] = int(size)
        _write(company_id, state)


def own_limit(company_id):
    return _read(company_id).get("limit")


def second_name(source, path):
    """Put the same file at `path` too without taking room for it again. A copy, where the disk
    cannot. Nothing in the app writes into a stored upload, so neither name can spoil the other."""
    try:
        os.link(source, path)
    except OSError:
        shutil.copy2(source, path)


# ---------------------------------------------------------------------------
# Old uploads: copies that nothing in the app opens any more
# ---------------------------------------------------------------------------
def _pinned(company_id):
    """The files a timed report reads again each time."""
    return {os.path.realpath(path if os.path.isabs(path) else os.path.join(config.PROJECT_ROOT, path))
            for job in metrics_store.list_scheduled_jobs(company_id)
            for item in job.get("fixed_file_paths") or ()
            for path in [item.get("path") if isinstance(item, dict) else item]
            if isinstance(path, str) and path}


def _over(job):
    """Whether the work that this upload was for has ended."""
    try:
        with open(os.path.join(config.data_path("MEMORY_DIR", "memory_store"), job + ".json"), "rb") as fh:
            return bool(_ENDED.search(fh.read()))
    except OSError:
        return False


def _old(account_id, company_id):
    """The folders with old uploads: what every finished piece of work was given, and all but the
    newest state of the files for timed reports. The figures and reports made from them stay."""
    newest = metrics_store.latest_upload_dir(company_id)
    batches = metrics_store.company_uploads_dir(company_id)
    found = [os.path.join(batches, name) for name in
             (os.listdir(batches) if os.path.isdir(batches) else ())]
    found = [path for path in found if path != newest and os.path.isdir(path)]
    for name, path in account_data._places(account_id, company_id):
        if name.startswith("runs/") and name.endswith("/uploads") and os.path.isdir(path) and _over(
                name.split("/")[1]):
            found.append(path)
    kept = _pinned(company_id)
    return [path for path in found if not any(
        os.path.realpath(full) in kept for _inside, full in account_data._files(path))]


def old_uploads(account_id, company_id):
    """How much room `tidy` would free."""
    # A file that also stands somewhere else stays there.
    names = {}
    for folder in _old(account_id, company_id):
        for _inside, full in account_data._files(folder):
            at = os.stat(full)
            size, here, links = names.get((at.st_dev, at.st_ino), (at.st_size, 0, at.st_nlink))
            names[(at.st_dev, at.st_ino)] = size, here + 1, links
    return sum(size for size, here, links in names.values() if here >= links)


def tidy(account_id, company_id):
    """Delete the old uploads, because the seller asked for it. Returns what could not be."""
    left = []
    for folder in _old(account_id, company_id):
        shutil.rmtree(folder, ignore_errors=True)
        if os.path.isdir(folder):
            left.append(folder)
    if left:
        log.warning("old uploads of company %s are left: %s", company_id, left)
    return left
