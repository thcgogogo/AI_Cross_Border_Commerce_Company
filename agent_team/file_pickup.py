"""
file_pickup.py — 自动收取文件: the seller drops exports into one folder and the finance
engines run on them (daily operator, after the five steps of the design doc: "Automatic
file pickup").

The seller's side of the promise:
  * one folder per account (config.pickup_dir()/<company id>), files directly in it only.
    Links are ignored, and a file is only ever read: never changed, moved or deleted;
  * off until the seller turns it on, and no model is ever called (`facts_only` runs):
    figures, lasting items and a plain report. 催收 drafts stay a run the seller starts.

Python decides everything, and holds back rather than guess:
  * what a file is comes from the columns the engine needs (the same column maps, with
    this account's own overrides). A purchase and a sales invoice list can look alike, so
    one is used only when its buyers and sellers tell which it is (`_invoice_side`);
  * which files run together (`_plan`): every file of a run covers the same days, and
    today's export waits for today's others instead of running against yesterday's. A run
    also waits for any file the last one used: without its ledger, 对账 would read the
    ledger's problems as solved. 三流合一's orders and 退税's invoices and receipts, optional
    on the upload form, are required here, where their absence would invent problems;
  * two files of one kind that cover the same days with different rows are two shops or
    two accounts (`_same_series`). Items follow one of them, so that workflow stops and
    says so.

Never twice: a file counts as used once `upload_coverage` has its digest (a hand upload
counts too), and each combination of files has its own job id, stored on its run row, so
one that failed is not tried again until a file changes. One check at a time per account:
`_claim` is a compare-and-set on the setting's row, because the Docker worker and the web
process can both start one.

The setting is one 定时任务 row (engine_kind = JOB_KIND), like 今日晨报. What the last check saw
is a JSON file under DATA_DIR/pickup_state/: a cache and the page's text, safe to delete.
"""
import hashlib
import json
import os
import stat
import tempfile
import time
import unicodedata
from collections import namedtuple
from datetime import date, datetime, timedelta

from sqlalchemy import or_

from . import (ar_aging_engine, ar_templates, config, coverage, crossborder_adapters,
               crossborder_orchestrator, crypto, db, invoice_audit_engine, metrics_store,
               operator_items, rebate_engine, security, settlement_engine, settlement_templates,
               site_owner,
               threeflow_engine, vatexempt_engine)
from .commerce_workflows import AR_LABELS, RECON_LABELS
from .memory import SharedMemory
from .models import (RUN_FAILED, RUN_KIND_AR, RUN_KIND_CROSSBORDER, RUN_KIND_RECON,
                     RUN_RUNNING, RUN_SUCCEEDED, SOURCE_LATEST_UPLOAD, Run, ScheduledJob,
                     SettlementReport, UploadCoverage)

JOB_KIND = "file_pickup"
JOB_NAME = "自动收取文件"
EVERY_MINUTES = 5
STATUS_CHECKING = "checking"
STATUS_NOTHING = "skipped_nothing_new"

EXTENSIONS = (".csv", ".xlsx", ".xls")
SETTLE_SECONDS = 30                 # a file younger than this may still be being written
_LEASE = timedelta(minutes=30)      # after this a check that never ended is taken over
_TOGETHER = 12 * 3600               # files that arrived this close belong to one export
_SERIES_MIN_ROWS = 5
_MAX_INTERRUPTED = 2                # a run cut short twice is not started a third time
_RECENT = 8
_LAYOUT = 1                         # raise when recognition changes: files are read again

# How a run treats a role. NEEDED: no run without it. EXTRA: used when it is there, and
# waited for once a run has used it. STANDING: an undated list, the newest file, reused.
NEEDED, EXTRA, STANDING = "needed", "extra", "standing"
# `needs`: canonical fields the engine cannot do without; a file must have their columns.
# `dates`: what places its rows in time. `key`: what makes a row itself, to tell two shops
# apart. The first role of each source is the one that shows the seller uses that workflow.
Role = namedtuple("Role", "label needs dates key use")
_CB = {kind: {role: label for role, _, _, label in cfg["roles"]}
       for kind, cfg in crossborder_orchestrator.REGISTRY.items()}


def _cb(kind, role, needs, key, use=NEEDED):
    label = _CB[kind][role].split("（")[0]      # without "（可由对账带入）": not so here
    return Role(label, needs, ("date",), key, use)


ROLES = {
    "settlement": {
        "platform": Role(RECON_LABELS["platform"],
                         ("merchant_order_no", "event_time", "gross_amount", "net_amount"),
                         ("event_time",), ("merchant_order_no",), NEEDED),
        "bank": Role(RECON_LABELS["bank"], ("event_time", "net_amount"), ("event_time",),
                     ("event_time", "net_amount", "counterparty"), NEEDED),
        "ledger": Role(RECON_LABELS["ledger"],
                       ("merchant_order_no", "event_time", "gross_amount"),
                       ("event_time",), ("merchant_order_no",), EXTRA),
    },
    "ar": {
        "invoices": Role(AR_LABELS["invoices"],
                         ("invoice_no", "customer_id", "issue_date", "gross_amount"),
                         ("issue_date", "due_date"), ("invoice_no",), NEEDED),
        "payments": Role(AR_LABELS["payments"], ("customer_id", "pay_date", "amount"),
                         ("pay_date",), ("payment_no", "customer_id", "pay_date", "amount"),
                         NEEDED),
        "customers": Role(AR_LABELS["customers"],
                          ("customer_id", "customer_name", "terms_days"), (),
                          ("customer_id",), STANDING),
    },
    "invoice": {
        "invoices": _cb("invoice", "invoices",
                        ("invoice_no", "seller", "amount", "tax_amount", "rate", "date"),
                        ("invoice_no",)),
        "sales": _cb("invoice", "sales", ("ref", "tax_amount", "date"), ("ref",), EXTRA),
    },
    "threeflow": {
        "customs": _cb("threeflow", "customs", ("ref", "amount", "date"), ("ref",)),
        "orders": _cb("threeflow", "orders", ("ref", "amount", "date"), ("ref",)),
        "receipts": _cb("threeflow", "receipts", ("ref", "amount", "date"), ("ref",)),
        "invoices": _cb("threeflow", "invoices", ("ref", "amount", "date"), ("ref",)),
        "logistics": _cb("threeflow", "logistics", ("waybill_no", "ref", "date"), ("ref",),
                         EXTRA),
    },
    "rebate": {
        "exports": _cb("rebate", "exports", ("ref", "fob_amount", "date"), ("ref", "customs_no")),
        "input_invoices": _cb("rebate", "input_invoices",
                              ("invoice_no", "seller", "amount", "tax_amount", "date"),
                              ("invoice_no",)),
        "receipts": _cb("rebate", "receipts", ("ref", "settled", "date"), ("ref",)),
    },
    "vatexempt": {
        "exports": _cb("vatexempt", "exports", ("ref", "amount", "registered", "date"),
                       ("ref",)),
        "cost_invoices": _cb("vatexempt", "cost_invoices", ("invoice_no", "amount", "date"),
                             ("invoice_no",), EXTRA),
    },
}
SOURCE_LABELS = {"settlement": "对账", "ar": "应收账款",
                 **{k: cfg["label"] for k, cfg in crossborder_orchestrator.REGISTRY.items()}}
_PAGES = {"settlement": "recon"}        # /cross-border/<page>/<run id>
_ENGINES = {"invoice": invoice_audit_engine, "threeflow": threeflow_engine,
            "rebate": rebate_engine, "vatexempt": vatexempt_engine}
# A platform pack with an adapter is recognised by the raw columns its adapter reads.
_ADAPTER_COLUMNS = {"amazon_ffv2": ("ffv2_columns",
                                    ("order_id", "amount_type", "amount", "posted_date"))}
_INPUT_LISTS = {("invoice", "invoices"), ("rebate", "input_invoices")}
_SALES_LISTS = {("threeflow", "invoices")}


class _FileChanged(Exception):
    """The file is not the one that was looked at: leave it to the next check."""


# ---------------------------------------------------------------------------
# The seller's setting (one 定时任务 row) and the folder
# ---------------------------------------------------------------------------
def offered(company_id):
    """Whether this account can put files into its folder: the owner always can, and everybody can
    where the app runs on their own computer. Without it the card is not shown, a request is
    refused, and a folder that was switched on before is left alone until it is offered again."""
    return config.pickup_for_everyone() or site_owner.is_owner(company_id)


def folder(company_id):
    return os.path.join(config.pickup_dir(), str(int(company_id)))


def get_job(company_id):
    """The account's pickup job, or None when it was never turned on."""
    return next((j for j in metrics_store.list_scheduled_jobs(company_id)
                 if j["engine_kind"] == JOB_KIND), None)


def save_job(company_id, *, enabled):
    """Turn the pickup on (creating its folder) or off; returns the job. Raises OSError
    when the folder cannot be created."""
    if enabled:
        os.makedirs(folder(company_id), exist_ok=True)
    job = get_job(company_id)
    if job:
        metrics_store.update_scheduled_job(company_id, job["id"], active=bool(enabled))
    elif enabled:
        metrics_store.create_scheduled_job(
            company_id, JOB_NAME, f"*/{EVERY_MINUTES} * * * *", engine_kind=JOB_KIND,
            source_mode=SOURCE_LATEST_UPLOAD, active=True)
    return get_job(company_id)


def _claim(job_id):
    """Take the account's check. False when one is already running."""
    now = datetime.utcnow()
    with db.session_scope() as s:
        return s.query(ScheduledJob).filter(
            ScheduledJob.id == job_id,
            or_(ScheduledJob.last_status.is_(None),
                ScheduledJob.last_status != STATUS_CHECKING,
                ScheduledJob.last_run_at < now - _LEASE),
        ).update({"last_status": STATUS_CHECKING, "last_run_at": now},
                 synchronize_session=False) == 1


def is_checking(job):
    at = (job or {}).get("last_run_at")
    return bool(at and job.get("last_status") == STATUS_CHECKING
                and datetime.fromisoformat(at) > datetime.utcnow() - _LEASE)


# ---------------------------------------------------------------------------
# What the last check saw (a cache and the page's text)
# ---------------------------------------------------------------------------
def _state_path(company_id):
    return os.path.join(config.data_path("DATA_DIR", "data"), "pickup_state",
                        f"{int(company_id)}.json")


def _load_state(company_id):
    try:
        with open(_state_path(company_id), encoding="utf-8") as fh:
            state = json.load(fh)
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(company_id, state):
    path = _state_path(company_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, ensure_ascii=False)
    os.replace(tmp, path)


# ---------------------------------------------------------------------------
# Reading the folder
# ---------------------------------------------------------------------------
def _list_folder(company_id):
    """{name: stat} of the export files directly in the folder. Links, subfolders, hidden
    files and Excel's own "~$" lock files are left out."""
    found = {}
    with os.scandir(folder(company_id)) as entries:
        for e in entries:
            if (e.name.startswith((".", "~$")) or not e.name.lower().endswith(EXTENSIONS)
                    or not e.is_file(follow_symlinks=False)):
                continue
            found[e.name] = os.stat(e.path, follow_symlinks=False)
    return found


def _arrived(st):
    """When the file came into the folder. Copying one in keeps its old mtime, so ctime too."""
    return max(st.st_mtime, st.st_ctime)


def _read(company_id, name):
    """One file's bytes. It is opened once, for reading, without following a link."""
    fd = os.open(os.path.join(folder(company_id), name),
                 os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    with os.fdopen(fd, "rb") as fh:
        if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
            raise OSError("not a regular file")
        return fh.read(config.MAX_UPLOAD_BYTES_PER_FILE + 1)


def _table(data, name):
    """The rows an engine would read from these bytes."""
    fd, tmp = tempfile.mkstemp(prefix="pickup-", suffix=os.path.splitext(name)[1].lower())
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        return settlement_engine._read_table(tmp)
    finally:
        os.unlink(tmp)


# ---------------------------------------------------------------------------
# What a file is
# ---------------------------------------------------------------------------
Unit = namedtuple("Unit", "source platform pack")


def units(company_id):
    """{key: Unit}: one per workflow, and one per platform for 对账, whose items are kept
    per platform. Packs carry this account's own column names."""
    out = {}
    for key in settlement_templates.list_pack_keys():
        pack = settlement_templates.apply_overrides(
            settlement_templates.load_pack(key), metrics_store.platform_overrides(company_id, key))
        out[f"settlement:{key}"] = Unit("settlement", key, pack)
    pack = ar_templates.load_pack(None)
    out["ar"] = Unit("ar", None, ar_templates.apply_overrides(
        pack, metrics_store.ar_format_overrides(company_id, pack.get("_key"))))
    for kind, engine in _ENGINES.items():
        out[kind] = Unit(kind, None, engine.DEFAULT_PACK)
    return out


def _fits(unit, role, headers):
    """Whether the file has every column this role's engine needs."""
    adapter = unit.pack.get("adapter") if role == "platform" else None
    if adapter:
        if adapter not in _ADAPTER_COLUMNS:
            return False
        block, needs = _ADAPTER_COLUMNS[adapter]
        columns = {**crossborder_adapters._DEFAULT_COLS, **(unit.pack.get(block) or {})}
    else:
        needs = ROLES[unit.source][role].needs
        columns = (unit.pack.get("column_map") or {}).get(role) or {}
    return all(columns.get(f) in headers for f in needs)


def _canonical(unit, role, records):
    """The rows as the engine itself reads them."""
    if unit.source == "settlement":
        adapter = crossborder_adapters.get_adapter(unit.pack) if role == "platform" else None
        if adapter:
            records, _ = adapter(records, unit.pack)
        return settlement_engine.normalize_rows(records, role, unit.pack, "")
    if unit.source == "ar":
        return ar_aging_engine.normalize_rows(records, role, unit.pack, "")
    return _ENGINES[unit.source].normalize_role(records, role, unit.pack)


def _plain(name):
    return "".join(unicodedata.normalize("NFKC", str(name or "")).split())


def _invoice_side(records, company_name, *, has_order_no):
    """"input" (进项), "sales" (销项) or None when the list does not say. An input list has
    one buyer, the seller's own company, and usually several suppliers; a sales list is
    the reverse."""
    columns = invoice_audit_engine.DEFAULT_PACK["column_map"]["invoices"]
    sellers = {_plain(r.get(columns["seller"])) for r in records} - {""}
    buyers = {_plain(r.get(columns["buyer_name"])) for r in records} - {""}
    own = _plain(company_name)
    if own and buyers == {own} and sellers != {own}:
        return "input"
    if own and sellers == {own} and buyers != {own}:
        return "sales"
    if len(buyers) == 1 and len(sellers) > 1:
        return "input"
    if len(sellers) == 1 and len(buyers) > 1:
        return "sales"
    # No buyer column. Several sellers are suppliers, unless the list also has export
    # order numbers: then they could be the seller's own two companies.
    if not buyers and len(sellers) > 1 and not has_order_no:
        return "input"
    return None


def _inspect(data, name, all_units, company_name):
    """What one file is: {"status": ok | unknown | unclear | unreadable, "reason",
    "matches": {unit key: {role, from, to}}}."""
    def no(status, reason):
        return {"status": status, "reason": reason, "matches": {}}

    if len(data) > config.MAX_UPLOAD_BYTES_PER_FILE:
        return no("unreadable", f"超过单个文件 {config.MAX_UPLOAD_BYTES_PER_FILE // (1024 * 1024)} MB 的上限")
    if security.looks_executable(data[:16]):
        return no("unreadable", "看起来是可执行程序，不是表格")
    try:
        records = _table(data, name)
    except OSError:     # this computer's problem (a full disk), not the file's
        raise
    except Exception:  # noqa: BLE001 — whatever pandas made of it, the seller needs one line
        return no("unreadable", "打不开这个文件，请确认它是 Excel 或 CSV 表格")
    if not records:
        return no("unreadable", "文件里没有数据行")
    headers = set(records[0])
    fits = {(key, role) for key, unit in all_units.items() for role in ROLES[unit.source]
            if _fits(unit, role, headers)}

    # The plainest lists fit inside richer files: only when the file is nothing else.
    for key, role, others in (("ar", "customers", {f for f in fits if f[0] == "ar"}),
                              ("vatexempt", "cost_invoices", fits)):
        if others - {(key, role)}:
            fits.discard((key, role))
    if not fits:
        return no("unknown", "表头对不上任何一种已知文件")

    as_input, as_sales = fits & _INPUT_LISTS, fits & _SALES_LISTS
    if as_input or as_sales:
        side = _invoice_side(records, company_name, has_order_no=bool(as_sales))
        if side != "input":
            fits -= as_input
        if side == "input" or (as_input and side != "sales"):
            fits -= as_sales
        if not fits:
            return no("unclear", {"sales": "这是销项发票，自动处理只用进项发票",
                                  "input": "这份进项发票缺少税额等必要的列"}.get(
                                      side, "看不出是进项发票还是销项发票"))
    if len({key for key, _ in fits}) < len(fits):
        return no("unclear", "表头同时像几种文件")

    matches = {}
    for key, role in sorted(fits):
        spec = ROLES[all_units[key].source][role]
        cov = coverage.role_coverage(role, _canonical(all_units[key], role, records), spec.dates)
        if not cov["row_count"] or (spec.dates and not cov["date_from"]):
            continue
        matches[key] = {"role": role, "from": cov["date_from"], "to": cov["date_to"]}
    return ({"status": "ok", "reason": "", "matches": matches} if matches
            else no("unreadable", "日期一列无法识别"))


def inspect(company_id, name, data):
    """What one file is, for a file that did not come from the folder (聊天)."""
    return _inspect(data, name, units(company_id),
                    metrics_store.get_profile(company_id).get("company_name"))


def in_words(company_id, found):
    """What `inspect` found ("银行流水，用于对账"), or "" when it is no finance export."""
    all_units = units(company_id)
    if found["status"] == "unclear":
        return f"财务文件，但{found['reason']}"
    uses = {}
    for key, match in found["matches"].items():
        source = all_units[key].source
        uses.setdefault(ROLES[source][match["role"]].label, []).append(SOURCE_LABELS[source])
    return "，或者".join(f"{label}，用于{'、'.join(dict.fromkeys(of))}" for label, of in uses.items())


def needs():
    """[(workflow, the files it cannot do without)]."""
    return [(SOURCE_LABELS[source], [r.label for r in roles.values() if r.use == NEEDED])
            for source, roles in ROLES.items()]


def _layout_key(all_units, company_name):
    """Changes when a file read earlier could now be recognised differently."""
    return hashlib.sha256(json.dumps(
        [_LAYOUT, company_name, {k: u.pack for k, u in all_units.items()}],
        sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def _scan(company_id, state, all_units):
    """Bring state["files"] in line with the folder, reading only new or changed files.
    Returns False while a file is still settling (nothing runs on half an export)."""
    company_name = metrics_store.get_profile(company_id).get("company_name")
    layout = _layout_key(all_units, company_name)
    known = state.get("files") if state.get("layout") == layout else {}
    files, settling = {}, []
    now = time.time()
    for name, st in sorted(_list_folder(company_id).items()):
        arrived = _arrived(st)
        stamp = [st.st_size, st.st_mtime_ns]
        entry = (known or {}).get(name)
        if not entry or entry["stamp"] != stamp:
            if 0 <= now - arrived < SETTLE_SECONDS:
                settling.append(name)
                continue
            try:
                data = _read(company_id, name)
            except OSError:         # no stamp: tried again at every check
                files[name] = {"stamp": None, "status": "unreadable", "matches": {}, "reason":
                               "现在读不了：可能正被其他程序打开，或没有读取权限"}
                continue
            entry = {"stamp": stamp, "digest": coverage.digest_bytes(data),
                     **_inspect(data, name, all_units, company_name)}
        files[name] = {**entry, "arrived": arrived, "modified": st.st_mtime}
    state.update(layout=layout, files=files, settling=settling)
    return not settling


# ---------------------------------------------------------------------------
# What has been used and tried
# ---------------------------------------------------------------------------
# used: {(role, digest): when}; roles and as_of (complete lists only): of the last run.
Past = namedtuple("Past", "used roles as_of")


def _history(company_id):
    """{unit key: Past} from every saved upload, by hand or picked up."""
    with db.session_scope() as s:
        platforms = dict(s.query(SettlementReport.run_id, SettlementReport.platform)
                         .filter_by(company_id=company_id).all())
        rows = [(r.source_kind, r.run_id, r.role, r.digest, r.created_at, r.as_of) for r in
                s.query(UploadCoverage).filter_by(company_id=company_id)
                .order_by(UploadCoverage.run_id.asc()).all()]
    past, last = {}, {}
    for source, run_id, role, digest, at, as_of in rows:
        key = f"settlement:{platforms.get(run_id)}" if source == "settlement" else source
        if last.get(key) != run_id:
            last[key] = run_id
            past[key] = Past(past[key].used if key in past else {}, set(), as_of)
        past[key].roles.add(role)
        if digest:
            past[key].used[(role, digest)] = (at - datetime(1970, 1, 1)).total_seconds()
    return past


def _job_id(company_id, key, combo):
    """One combination of files, always the same id: letters, digits and "-". An 应收 list
    saved again unchanged on a later day is another one: more of it may be due by then."""
    parts = [key, sorted((role, f["digest"]) for role, f in combo.items())]
    if key == "ar":
        parts.append(_saved_on(combo["invoices"]).isoformat())
    parts = json.dumps(parts)
    return f"pickup-{int(company_id)}-{hashlib.sha256(parts.encode()).hexdigest()[:20]}"


def _tried(company_id):
    """The combinations not to run again: finished, failed, or cut short too often. Also
    closes a run the last check left open (the app stopped): this check holds the claim,
    so nothing of this account is running."""
    done, cut = set(), {}
    with db.session_scope() as s:
        for run in (s.query(Run).filter(Run.company_id == company_id,
                                        Run.report_path.like(f"pickup-{int(company_id)}-%"))
                    .all()):
            if run.status == RUN_RUNNING:
                run.status, run.finished_at = RUN_FAILED, datetime.utcnow()
                run.report_path += "-cut"
            if run.report_path.endswith("-cut"):
                job_id = run.report_path[:-len("-cut")]
                cut[job_id] = cut.get(job_id, 0) + 1
            else:
                done.add(run.report_path)
    return done | {job_id for job_id, n in cut.items() if n >= _MAX_INTERRUPTED}


# ---------------------------------------------------------------------------
# Which files run together
# ---------------------------------------------------------------------------
def _files_for(state, key):
    """This workflow's files as dicts, identical copies counted once (the latest)."""
    by_content = {}
    for name, entry in (state.get("files") or {}).items():
        match = entry["matches"].get(key)
        if not match:
            continue
        start, end = (date.fromisoformat(match[k]) if match[k] else None for k in ("from", "to"))
        if end:     # one mistyped date must not cover the days after the file came
            end = max(start, min(end, _day(entry["arrived"])))
        f = {"name": name, "role": match["role"], "digest": entry["digest"],
             "from": start, "to": end,
             "arrived": entry["arrived"], "modified": entry["modified"]}
        same = by_content.get((f["role"], f["digest"]))
        if not same or same["arrived"] < f["arrived"]:
            by_content[(f["role"], f["digest"])] = f
    return list(by_content.values())


def _day(at):
    return datetime.fromtimestamp(at, config.app_timezone()).date()


def _saved_on(f):
    """The day this file was saved. An 应收 list says what was unpaid on that day."""
    return min(_day(f["modified"]), operator_items.business_today())


def _shared_days(a, b):
    return (min(a["to"], b["to"]) - max(a["from"], b["from"])).days + 1


def _covers(a, b):
    return a["from"] <= b["from"] and a["to"] >= b["to"]


def _replaced(f, files):
    """A newer file of the same kind covers everything this one does."""
    return any(g["role"] == f["role"] and g["modified"] > f["modified"] and _covers(g, f)
               for g in files if g is not f)


def _plan(company_id, key, source, files, past, tried):
    """The next run of one workflow: (combo, None), {role: file}, or (None, lacking),
    where lacking = (file, [roles]) is what the oldest waiting file needs, or None when
    there is nothing to do."""
    roles = ROLES[source]
    must = [r for r, spec in roles.items() if spec.use == NEEDED or r in past.roles]

    def unused(f):
        return (f["role"], f["digest"]) not in past.used

    def fresh(f):       # exported again without a change still counts as today's
        return unused(f) or f["arrived"] > past.used[(f["role"], f["digest"])]

    def together(a, b):
        return abs(a["arrived"] - b["arrived"]) <= _TOGETHER

    if source == "ar":
        # A complete list: only the newest of each says what is outstanding now.
        newest = {r: max(have, key=lambda f: f["modified"]) for r in roles
                  if (have := [f for f in files if f["role"] == r])}
        new = [f for r, f in newest.items() if roles[r].use != STANDING and (
            unused(f) or r == "invoices" and past.as_of and _saved_on(f) > past.as_of)]
        if not new:
            return None, None
        combo = {r: f for r, f in newest.items()
                 if roles[r].use == STANDING or fresh(f) or any(together(f, n) for n in new)}
        lacking = [r for r in must if r not in combo]
        if lacking:
            return None, (new[0], lacking)
        return (None if _job_id(company_id, key, combo) in tried else combo), None

    waiting = None
    for f in sorted((f for f in files if unused(f) and not _replaced(f, files)),
                    key=lambda f: (f["to"], f["from"], f["modified"])):
        combo = {f["role"]: f}
        for role in roles.keys() - {f["role"]}:
            fitting = [p for p in files if p["role"] == role and _shared_days(p, f) > 0
                       and (fresh(p) or _covers(p, f) or together(p, f))]
            if fitting:
                combo[role] = max(fitting, key=lambda p: (_shared_days(p, f), fresh(p),
                                                          p["to"], p["modified"]))
        lacking = [r for r in must if r not in combo]
        if lacking:
            waiting = waiting or (f, lacking)
        elif _job_id(company_id, key, combo) not in tried:
            return combo, None
    return None, waiting


def _same_series(unit, role, a, b, rows_a, rows_b):
    """False when two files of one kind cover the same days with mostly different rows:
    two shops or two accounts. The first and last shared day are left out, since a file
    may start or stop part-way through them."""
    spec = ROLES[unit.source][role]

    def keys(rows):
        out = set()
        for row in _canonical(unit, role, rows):
            day = next((row[d] for d in spec.dates if row.get(d)), None)
            if unit.source == "ar" or (day and max(a["from"], b["from"]) < day
                                       < min(a["to"], b["to"])):
                out.add(tuple(str(row.get(k) or "") for k in spec.key))
        return out

    ka, kb = keys(rows_a), keys(rows_b)
    small = min(len(ka), len(kb))
    return small < _SERIES_MIN_ROWS or 2 * len(ka & kb) >= small


def _two_series(company_id, state, key, unit, files, past):
    """A pair of files that belong to two different shops or accounts, or None. Neighbours
    in date order are compared, starting from the newest used file. Verdicts are cached."""
    for role, spec in ROLES[unit.source].items():
        if spec.use == STANDING:
            continue
        mine = [f for f in files if f["role"] == role]
        new = sorted((f for f in mine if (role, f["digest"]) not in past.used),
                     key=lambda f: (f["to"], f["from"], f["name"]))
        used = [f for f in mine if (role, f["digest"]) in past.used]
        if new and used:
            new.insert(0, max(used, key=lambda f: (f["to"], f["modified"])))
        for a, b in zip(new, new[1:]):
            if (abs(a["arrived"] - b["arrived"]) > _TOGETHER if unit.source == "ar"
                    else _shared_days(a, b) < 3):
                continue
            seen = state["files"][b["name"]].setdefault("series", {})
            pair = f"{key}:{a['digest']}"
            if pair not in seen:
                rows = [_table(_same_bytes(company_id, f), f["name"]) for f in (a, b)]
                seen[pair] = _same_series(unit, role, a, b, *rows)
            if not seen[pair]:
                return role, a["name"], b["name"]
    return None


# ---------------------------------------------------------------------------
# One run
# ---------------------------------------------------------------------------
def _same_bytes(company_id, f):
    """The file's bytes, if it is still the file that was looked at."""
    try:
        data = _read(company_id, f["name"])
    except OSError as e:
        raise _FileChanged(f["name"]) from e
    if coverage.digest_bytes(data) != f["digest"]:
        raise _FileChanged(f["name"])
    return data


def _orchestrator(unit, memory, files_by_role, saved_on, ids):
    # Imported here: they pull in the model router, which no other part of this needs.
    if unit.source == "settlement":
        from .settlement_orchestrator import SettlementOrchestrator
        return SettlementOrchestrator(memory, files_by_role, platform_key=unit.platform,
                                      facts_only=True, **ids)
    if unit.source == "ar":
        from .ar_orchestrator import AROrchestrator
        return AROrchestrator(memory, files_by_role, facts_only=True, saved_on=saved_on, **ids)
    return crossborder_orchestrator.CrossBorderRunner(memory, unit.source, files_by_role,
                                                      facts_only=True, **ids)


def _run(company_id, account_id, key, unit, combo):
    """Run one workflow on copies of these files; returns the page's line about it."""
    contents = {role: (f["name"], _same_bytes(company_id, f)) for role, f in combo.items()}
    return run(company_id, account_id, unit, contents, job_id=_job_id(company_id, key, combo),
               goal=f"{JOB_NAME}：{SOURCE_LABELS[unit.source]}",
               saved_on=_saved_on(next(iter(combo.values()))))


def run(company_id, account_id, unit, contents, *, job_id, goal, saved_on):
    """Run one workflow without a model on `contents`, {role: (name, bytes)}. `saved_on` is the
    day an 应收 list counts for. Never raises: the outcome says what went wrong."""
    copies = os.path.join(config.data_path("UPLOAD_DIR", "uploads"), job_id)
    os.makedirs(copies, exist_ok=True)
    files_by_role = {}
    for role, (name, data) in contents.items():
        path = os.path.join(copies, role + os.path.splitext(name)[1].lower())
        with open(path, "wb") as fh:
            fh.write(data)
        crypto.encrypt_file_in_place(path)
        files_by_role[role] = (path, name)
    memory = SharedMemory(job_id, owner_account_id=account_id, goal=goal,
                          store_dir=config.data_path("MEMORY_DIR", "memory_store"),
                          output_dir=os.path.join(config.data_path("OUTPUT_DIR", "outputs"), job_id))
    kind = {"settlement": RUN_KIND_RECON, "ar": RUN_KIND_AR}.get(unit.source, RUN_KIND_CROSSBORDER)
    run_id = metrics_store.create_run(company_id, goal, kind=kind, report_path=job_id)
    try:
        _orchestrator(unit, memory, files_by_role, saved_on, {
            "company_id": company_id, "run_id": run_id, "account_id": account_id}).run()
    except Exception as e:  # noqa: BLE001 — recorded; the next workflow still runs
        if memory.snapshot().get("status") != "error":
            memory.set_error(f"{type(e).__name__}: {e}")
        metrics_store.finish_run(run_id, RUN_FAILED, report_path=job_id)
    status = (metrics_store.get_run(run_id) or {}).get("status")
    return {"run_id": run_id, "source": unit.source, "status": status,
            "files": [name for name, _data in contents.values()],
            "error": "" if status == RUN_SUCCEEDED
            else str(memory.snapshot().get("error") or "运行中断")[:200]}


# ---------------------------------------------------------------------------
# One check
# ---------------------------------------------------------------------------
def _span(f):
    return f"（{f['from']} 至 {f['to']}）" if f["from"] else ""


def _waiting_line(source, lacking):
    f, roles = lacking
    names = "、".join(ROLES[source][r].label for r in roles)
    line = f"{ROLES[source][f['role']].label}「{f['name']}」{_span(f)}还缺同期的{names}"
    habit = [ROLES[source][r].label for r in roles if ROLES[source][r].use != NEEDED]
    if habit:       # a run by hand without it becomes the last one, and ends the wait
        line += f"。上次核算用了{'、'.join(habit)}，以后不用的话，请先手动核算一次"
    return line


def check(company_id, account_id, *, patient=False):
    """Look in the folder once and run every workflow whose files are complete. Returns the
    status also stored on the job row, or None when the pickup is off or a check is already
    running. `patient` waits for files that were only just dropped in (the 立即检查 button)."""
    job = get_job(company_id) if offered(company_id) else None
    if not job or not job["active"] or not _claim(job["id"]):
        return None
    status = RUN_FAILED
    state = _load_state(company_id)
    try:
        status = _check(company_id, account_id, job["id"], state, patient)
    finally:
        state["checked_at"] = datetime.utcnow().isoformat()
        try:
            _save_state(company_id, state)
        finally:
            metrics_store.mark_job_run(job["id"], status)
    return status


def _check(company_id, account_id, job_id, state, patient):
    state["folder_error"] = ""
    all_units = units(company_id)
    until = time.time() + SETTLE_SECONDS + 5
    try:
        os.makedirs(folder(company_id), exist_ok=True)
        while not _scan(company_id, state, all_units):
            if not patient or time.time() > until:
                return STATUS_NOTHING
            time.sleep(1)
    except OSError as e:
        state["folder_error"] = f"文件夹打不开（{type(e).__name__}）"
        return RUN_FAILED

    tried, past = _tried(company_id), _history(company_id)
    state["waiting"], outcomes = [], []
    in_use = set()          # the workflows the seller uses
    for key, unit in all_units.items():
        files = _files_for(state, key)
        mine = past.get(key) or Past({}, set(), None)
        anchor = next(iter(ROLES[unit.source]))
        if not any(f["role"] == anchor for f in files) and not mine.roles:
            continue        # a bank statement alone does not say which platform it is for
        in_use.add(key)
        while True:
            try:
                pair = _two_series(company_id, state, key, unit, files, mine)
                if pair:
                    role, a, b = pair
                    state["waiting"].append({"source": unit.source, "text":
                        f"「{a}」和「{b}」都是{ROLES[unit.source][role].label}，日期重叠但内容"
                        "几乎不同，像是两个店铺或两个账户。请在文件夹里只保留其中一个的文件"})
                    break
                combo, lacking = _plan(company_id, key, unit.source, files, mine, tried)
                if combo is None:
                    if lacking:
                        state["waiting"].append({"source": unit.source,
                                                 "text": _waiting_line(unit.source, lacking)})
                    break
                if not (get_job(company_id) or {}).get("active"):
                    return STATUS_NOTHING       # turned off meanwhile
                metrics_store.mark_job_run(job_id, STATUS_CHECKING)     # keep the claim
                outcome = _run(company_id, account_id, key, unit, combo)
            except _FileChanged:
                break                           # replaced meanwhile: the next check
            outcomes.append(outcome)
            tried.add(_job_id(company_id, key, combo))
            state["recent"] = [{**outcome, "at": datetime.utcnow().isoformat()},
                               *(state.get("recent") or [])][:_RECENT]
            _save_state(company_id, state)
            mine = _history(company_id).get(key) or mine

    # Recognised, but nothing in the folder or the history says which workflow it is for.
    for name, entry in state["files"].items():
        if entry["matches"] and not in_use & entry["matches"].keys():
            key, match = next(iter(entry["matches"].items()))
            source = all_units[key].source
            anchor = next(iter(ROLES[source].values())).label
            state["waiting"].append({"source": source, "text":
                f"{ROLES[source][match['role']].label}「{name}」还缺同期的{anchor}"})
    if not outcomes:
        return STATUS_NOTHING
    return RUN_SUCCEEDED if all(o["status"] == RUN_SUCCEEDED for o in outcomes) else RUN_FAILED


# ---------------------------------------------------------------------------
# What the page shows
# ---------------------------------------------------------------------------
def payload(company_id):
    """The 自动收取文件 card: the setting and what the last check saw. For an account that has no
    folder here only that."""
    if not offered(company_id):
        return {"offered": False, "enabled": False}
    job = get_job(company_id)
    state = _load_state(company_id) if job else {}
    recent = []
    for r in state.get("recent") or []:
        run = metrics_store.get_run(r.get("run_id"))
        if run and run.get("company_id") == company_id:
            page = _PAGES.get(r["source"], r["source"])
            recent.append({**r, "label": SOURCE_LABELS[r["source"]],
                           "link": f"/cross-border/{page}/{r['run_id']}"})
    return {
        "offered": True,
        "enabled": bool(job and job["active"]),
        "folder": folder(company_id),
        "every_minutes": EVERY_MINUTES,
        "checking": is_checking(job),
        "checked_at": state.get("checked_at"),
        "folder_error": state.get("folder_error") or "",
        "settling": state.get("settling") or [],
        "waiting": [{**w, "label": SOURCE_LABELS[w["source"]]}
                    for w in state.get("waiting") or []],
        # Only what a file is can be told by hand; the other problems are in the file.
        "problems": [{"name": name, "reason": e["reason"], "by_hand": e["status"] == "unclear"}
                     for name, e in (state.get("files") or {}).items() if e["status"] != "ok"],
        "recent": recent,
        "workflows": [{"label": SOURCE_LABELS[source],
                       "needs": [r.label for r in roles.values() if r.use == NEEDED],
                       "extra": [r.label for r in roles.values() if r.use != NEEDED]}
                      for source, roles in ROLES.items()],
    }
