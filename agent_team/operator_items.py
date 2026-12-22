"""
operator_items.py — The daily operator's lasting items (design doc: "Daily operator:
lasting items and the morning page").

Step 1 records what each engine run's input files cover (`upload_coverage`). Step 2,
`ingest_run`, turns each run's exceptions into lasting `operator_items` with an
append-only `operator_item_events` history:

  - one item per real problem, found again by an identity key that stays the same
    between exports (`item_identity`);
  - an item closes by data only when a later file that covers its date no longer
    contains it. 应收 and 现金位置 are complete lists, so every later file covers every
    item; the other sources are date ranges, and an item dated before a run's window
    goes "out of window" instead of closing;
  - safeguards hold suspicious closures as one batch for the seller (a mass closure, a
    file cut off part-way), ignore an older file uploaded after a newer one, and skip a
    file uploaded twice;
  - a paper whose order was placed before the orders file is not a missing order
    (`_beyond_the_orders_file`), and an order whose papers may still be on their way is not
    listed until they are later than usual, or until no later file can show them
    (`_left_waiting`);
  - an order whose missing papers turn up after it has left the files is closed by them
    (`_papers_came`), and an upload without the file that would show a 退税 problem never
    closes it (`_shown`);
  - the seller's decide / snooze / confirm / reject / undo, and the ranking the morning
    page uses.

Python decides what exists, what closes and in what order. Nothing here calls a model,
sends a message or moves money. Every query filters on company_id. Amounts stay in
their own source and currency and are never summed across sources.
"""

import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from sqlalchemy.exc import IntegrityError

from . import config, db, rebate_engine
from .models import (COVERAGE_COMPLETE, COVERAGE_KINDS, COVERAGE_RANGE, ITEM_CLOSED_BY_DATA,
                     ITEM_DECIDED, ITEM_HELD, ITEM_KEY_STRONG, ITEM_KEY_WEAK, ITEM_OPEN,
                     ITEM_OUT_OF_WINDOW, ITEM_SNOOZED, ITEM_STATES, ARFlag, CashPositionReport,
                     CrossBorderFlag, CrossBorderReport,
                     OperatorItem, OperatorItemEvent, SettlementException, SettlementReport,
                     UploadCoverage)

# The engines whose results carry a `coverage` block, by the source_kind stored here.
SOURCE_KINDS = ("settlement", "ar", "threeflow", "rebate", "invoice", "vatexempt")
CROSSBORDER_KINDS = ("threeflow", "rebate", "invoice", "vatexempt")
# Sources that become lasting items: the engines above plus the 现金位置 crunch.
ITEM_SOURCES = SOURCE_KINDS + ("cash",)
# Complete lists: a later run covers every item of the source, whatever its date.
COMPLETE_SOURCES = ("ar", "cash")

# Event kinds (operator_item_events.kind).
EV_NEW = "new"
EV_SEEN = "seen"
EV_AMOUNT = "amount_changed"
EV_CAUSE = "cause_changed"
EV_REOPENED = "reopened"
EV_CLOSED = "closed_by_data"
EV_OUT = "out_of_window"
EV_HELD = "held"
EV_RELEASED = "released"
EV_SNOOZED = "snoozed"
EV_WOKE = "woke"
EV_DECIDED = "decided"
SIGHTING_EVENTS = (EV_NEW, EV_SEEN, EV_AMOUNT, EV_CAUSE, EV_REOPENED)

# The worklist table each source's exceptions are saved to, for latest_row_ref.
_WORKLISTS = {"settlement": (SettlementException, "settlement_exceptions"),
              "ar": (ARFlag, "ar_flags")}
_WORKLISTS.update({k: (CrossBorderFlag, "crossborder_flags") for k in CROSSBORDER_KINDS})

# How many other uploads are asked about an order (三流合一, 退税) this one cannot judge.
# More than one, so a cut-off or wrong file among them does not lose the answer.
_EARLIER_FILES = 3

_CENT = Decimal("0.01")
_ZERO = Decimal("0")


def _date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _iso(value):
    return value.isoformat() if value else None


def _dec(value):
    try:
        return Decimal(str(value if value not in (None, "") else 0)).quantize(_CENT)
    except (InvalidOperation, ValueError):
        return _ZERO


def business_today():
    """The seller's today in config.app_timezone(), so a server running in UTC still
    follows the seller's day. The server's own date when the timezone is unknown."""
    tz = config.app_timezone()
    return datetime.now(tz).date() if tz is not None else date.today()


def _business_date(utc_dt):
    """A stored naive-UTC time as a date in the business timezone."""
    if utc_dt is None:
        return None
    tz = config.app_timezone()
    if tz is None:
        return utc_dt.date()
    return utc_dt.replace(tzinfo=timezone.utc).astimezone(tz).date()


# ---------------------------------------------------------------------------
# Step 1 — what each run's files cover
# ---------------------------------------------------------------------------
def save_upload_coverage(company_id, run_id, source_kind, coverage):
    """Replace this run's coverage rows with the engine's `coverage` block. Idempotent on
    re-save (the run's previous rows are deleted first). Returns the number of rows."""
    if not company_id or not run_id or not coverage:
        return 0
    if source_kind not in SOURCE_KINDS:
        raise ValueError(f"unknown source_kind: {source_kind!r}")
    kind = coverage.get("kind") or COVERAGE_RANGE
    if kind not in COVERAGE_KINDS:
        raise ValueError(f"unknown coverage kind: {kind!r}")
    as_of = _date(coverage.get("as_of"))
    files = [f for f in (coverage.get("files") or []) if f.get("role")]
    with db.session_scope() as s:
        (s.query(UploadCoverage)
         .filter_by(company_id=company_id, run_id=run_id).delete())
        for f in files:
            s.add(UploadCoverage(
                company_id=company_id, run_id=run_id, source_kind=source_kind,
                coverage_kind=kind, role=str(f["role"])[:32],
                file_name=(str(f.get("file") or "")[:255] or None),
                date_from=_date(f.get("date_from")), date_to=_date(f.get("date_to")),
                as_of=as_of,
                row_count=int(f.get("row_count") or 0),
                dated_rows=int(f.get("dated_rows") or 0),
                digest=(f.get("digest") or None),
            ))
    return len(files)


def list_upload_coverage(company_id, run_id=None, source_kind=None):
    """Coverage rows for an account (optionally one run / one source), oldest first."""
    if not company_id:
        return []
    with db.session_scope() as s:
        q = s.query(UploadCoverage).filter_by(company_id=company_id)
        if run_id:
            q = q.filter_by(run_id=run_id)
        if source_kind:
            q = q.filter_by(source_kind=source_kind)
        return [{
            "run_id": r.run_id, "source_kind": r.source_kind,
            "coverage_kind": r.coverage_kind, "role": r.role, "file_name": r.file_name,
            "date_from": r.date_from.isoformat() if r.date_from else None,
            "date_to": r.date_to.isoformat() if r.date_to else None,
            "as_of": r.as_of.isoformat() if r.as_of else None,
            "row_count": r.row_count, "dated_rows": r.dated_rows, "digest": r.digest,
        } for r in q.order_by(UploadCoverage.id.asc()).all()]


# ---------------------------------------------------------------------------
# Identity keys and the run's window
# ---------------------------------------------------------------------------
def _part(value, limit=96):
    return str(value or "").strip().replace("|", "/")[:limit]


def item_identity(source_kind, exc, *, scope=""):
    """(item_key, key_strength, ref) for one engine exception. Keys use fields that stay
    the same between exports (design doc, "Matching and lifecycle"):

      对账       platform · layer · bucket · first platform/bank/ledger ref  (no cause:
                 a better attribution changes the cause of the same gap)
      应收       customer · invoice; customer · cause for customer-level flags
      跨境 four  reference · cause (one order can carry several problems)
      现金位置   one crunch item per company
      no ref     source · cause, weak: an aggregate that never closes one by one
    """
    cause = _part(exc.get("cause"), 64) or "未分类"
    if source_kind == "cash":
        return "crunch", ITEM_KEY_STRONG, ""
    if source_kind == "settlement":
        platform = _part(scope, 48)
        ref = next((str(exc.get(f)).strip() for f in ("platform_ref", "bank_ref", "ledger_ref")
                    if str(exc.get(f) or "").strip()), "")
        if ref:
            return ("|".join((platform, _part(exc.get("layer"), 16),
                              _part(exc.get("bucket"), 24), _part(ref, 128))),
                    ITEM_KEY_STRONG, ref[:128])
        return "|".join((platform, "weak", cause)), ITEM_KEY_WEAK, ""
    if source_kind == "ar":
        cust = str(exc.get("customer_ref") or "").strip()
        inv = str(exc.get("invoice_ref") or "").strip()
        if inv:
            return "|".join(("inv", _part(cust), _part(inv, 128))), ITEM_KEY_STRONG, inv[:128]
        if cust:
            return "|".join(("cust", _part(cust), cause)), ITEM_KEY_STRONG, cust[:128]
        return "|".join(("weak", cause)), ITEM_KEY_WEAK, ""
    if source_kind in CROSSBORDER_KINDS:
        ref = str(exc.get("ref") or "").strip()
        if ref:
            return "|".join((_part(ref, 128), cause)), ITEM_KEY_STRONG, ref[:128]
        return "|".join(("weak", cause)), ITEM_KEY_WEAK, ""
    raise ValueError(f"unknown source_kind: {source_kind!r}")


def _scope_prefix(source_kind, scope):
    """Items a run of this source can speak about. 对账 runs are per platform: a WeChat
    file says nothing about Alipay items, so its keys start with the platform."""
    return (_part(scope, 48) + "|") if source_kind == "settlement" else ""


def run_window(source_kind, coverage):
    """(kind, start, end) of one run.

    Range sources: the narrowest window every dated file reaches (the latest date_from,
    the earliest date_to). A problem is only proven gone where every file that could
    show it reaches. None, None when no file has dates or the files don't overlap.
    Complete sources (应收, 现金位置): (complete, None, as_of)."""
    coverage = coverage or {}
    if source_kind in COMPLETE_SOURCES or coverage.get("kind") == COVERAGE_COMPLETE:
        return COVERAGE_COMPLETE, None, _date(coverage.get("as_of"))
    froms, tos = [], []
    for f in coverage.get("files") or []:
        d_from, d_to = _date(f.get("date_from")), _date(f.get("date_to"))
        if d_from and d_to:
            froms.append(d_from)
            tos.append(d_to)
    if not froms:
        return COVERAGE_RANGE, None, None
    start, end = max(froms), min(tos)
    if start > end:
        return COVERAGE_RANGE, None, None
    return COVERAGE_RANGE, start, end


def _cash_exceptions(result):
    crunch = (result or {}).get("crunch") or None
    if not crunch or not crunch.get("date"):
        return []
    return [{"cause": "现金紧张", "amount": crunch.get("shortfall") or 0,
             "event_date": crunch.get("date"), "deadline": crunch.get("date"),
             "currency": "CNY",
             "detail": f"第 {crunch.get('week')} 周可用资金低于安全垫"}]


def _cash_as_of(result):
    result = result or {}
    return ((result.get("summary") or {}).get("as_of")
            or (result.get("data_completeness") or {}).get("as_of"))


def _currency(exc):
    cur = exc.get("currency")
    if not cur:
        cur = next((s.get("currency") for s in (exc.get("sources") or [])
                    if isinstance(s, dict) and s.get("currency")), None)
    return (str(cur).strip().upper()[:8] or None) if cur else None


def _sightings(source_kind, exceptions, scope, row_refs):
    """Group one run's exceptions by identity key. Within one run and one source, two
    exceptions with the same key (or weak items of one cause) add up."""
    out = {}
    for i, exc in enumerate(exceptions):
        if not isinstance(exc, dict):
            continue
        key, strength, ref = item_identity(source_kind, exc, scope=scope)
        amount = _dec(exc.get("amount"))
        dated = strength == ITEM_KEY_STRONG
        event_date = _date(exc.get("event_date")) if dated else None
        deadline = _date(exc.get("deadline"))
        if source_kind == "ar" and dated and exc.get("invoice_ref"):
            deadline = event_date   # an overdue invoice's due date (design: 应收 due dates)
        cur = out.get(key)
        if cur is None:
            out[key] = {
                "key": key, "strength": strength, "ref": ref,
                "cause": str(exc.get("cause") or "")[:64] or None,
                "severity": (str(exc.get("severity") or exc.get("grade") or "")[:8] or None),
                "event_date": event_date, "deadline": deadline, "amount": amount,
                "currency": _currency(exc), "count": 1,
                "row_ref": row_refs[i] if i < len(row_refs) else None,
                # 三流合一 only: set when the ref has no row in the orders file
                "order": exc.get("order"), "orders_from": _date(exc.get("orders_from")),
                # 三流合一, 退税: the kinds of paper missing, and whether they may still come
                "missing": set(exc.get("missing") or ()), "waiting": bool(exc.get("waiting")),
            }
        else:
            cur["amount"] += amount
            cur["count"] += 1
            if event_date and (cur["event_date"] is None or event_date < cur["event_date"]):
                cur["event_date"] = event_date
            if deadline and (cur["deadline"] is None or deadline < cur["deadline"]):
                cur["deadline"] = deadline
    return out


def _row_refs(s, company_id, run_id, source_kind, n):
    """`<table>:<id>` of this run's worklist rows, in the order the exceptions were saved
    (save_*_report inserts them in order). Empty when the counts don't line up."""
    spec = _WORKLISTS.get(source_kind)
    if not spec or not n:
        return []
    model, table = spec
    q = s.query(model.id).filter_by(company_id=company_id, run_id=run_id)
    if model is CrossBorderFlag:
        q = q.filter_by(engine_kind=source_kind)
    ids = [r[0] for r in q.order_by(model.id.asc()).all()]
    return [f"{table}:{i}" for i in ids] if len(ids) == n else []


# ---------------------------------------------------------------------------
# Safeguards that read earlier uploads
# ---------------------------------------------------------------------------
def _previous_coverage(s, company_id, run_id, source_kind, scope):
    """Earlier upload_coverage rows of the same source (and, for 对账, platform)."""
    rows = (s.query(UploadCoverage)
            .filter(UploadCoverage.company_id == company_id,
                    UploadCoverage.source_kind == source_kind,
                    UploadCoverage.run_id != run_id)
            .order_by(UploadCoverage.id.asc()).all())
    if source_kind == "settlement" and rows:
        same = {r.run_id for r in s.query(SettlementReport.run_id, SettlementReport.platform)
                .filter_by(company_id=company_id).all()
                if _part(r.platform, 48) == _part(scope, 48)}
        rows = [r for r in rows if r.run_id in same]
    return rows


def _same_file_run(previous, coverage):
    """The latest earlier run whose files have exactly this run's digests, else None. A
    complete list saved again on a later day is not the same: by then more may be due."""
    files = [f for f in (coverage or {}).get("files") or [] if f.get("role")]
    mine = {f["role"]: f.get("digest") for f in files}
    if not mine or not all(mine.values()):
        return None
    as_of = _date(coverage.get("as_of"))
    by_run = {}
    for r in previous:
        if not (as_of and r.as_of and r.as_of < as_of):
            by_run.setdefault(r.run_id, {})[r.role] = r.digest
    for rid in sorted(by_run, reverse=True):
        if by_run[rid] == mine:
            return rid
    return None


def _overlaps(a_from, a_to, b_from, b_to):
    if not (a_from and a_to and b_from and b_to):
        return True     # unknown dates: assume they overlap and stay careful
    return a_from <= b_to and b_from <= a_to


def _cutoff_flags(previous, coverage):
    """Files with fewer rows than operator_cutoff_ratio() of the previous file of the same
    role, with overlapping dates: a file cut off part-way, or the wrong file."""
    ratio = config.operator_cutoff_ratio()
    latest = {}
    for r in previous:
        latest[r.role] = r          # ascending ids: the last one wins
    flags = []
    for f in (coverage or {}).get("files") or []:
        prev = latest.get(f.get("role"))
        rows = int(f.get("row_count") or 0)
        if prev is None or not prev.row_count:
            continue
        if rows < ratio * prev.row_count and _overlaps(
                _date(f.get("date_from")), _date(f.get("date_to")),
                prev.date_from, prev.date_to):
            flags.append({"role": f.get("role"), "rows": rows,
                          "previous_rows": prev.row_count, "previous_run": prev.run_id})
    return flags


def _windows(previous, source_kind, today):
    """[(end, run_id, kind, start)] of the earlier uploads, by the date their files reach.
    A window past `today` comes from a mistyped date and proves nothing."""
    runs = {}
    for r in previous:
        runs.setdefault(r.run_id, []).append(r)
    windows = []
    for run_id, rows in runs.items():
        kind, start, end = run_window(source_kind, {
            "kind": rows[0].coverage_kind, "as_of": rows[0].as_of,
            "files": [{"date_from": r.date_from, "date_to": r.date_to} for r in rows]})
        if end is not None and end <= today:
            windows.append((end, run_id, kind, start))
    return sorted(windows, key=lambda w: w[:2])


def _crossborder_results(s, company_id, run_ids):
    """The stored 跨境 engine results of these runs, oldest first."""
    results = []
    if run_ids:
        for row in (s.query(CrossBorderReport)
                    .filter(CrossBorderReport.company_id == company_id,
                            CrossBorderReport.run_id.in_(run_ids))
                    .order_by(CrossBorderReport.run_id.asc()).all()):
            try:
                results.append(json.loads(row.summary_json or "{}"))
            except ValueError:
                continue
    return results


def _earlier_orders(s, company_id, previous, orders_from):
    """{ref: order date} from the few 三流合一 uploads that best cover the days just before
    `orders_from`: up to the day before it, then as far back as possible. In a rolling
    export that is the upload about one file length ago, not the latest one."""
    spans = {}
    for r in previous:
        if r.date_from and r.date_to:
            lo, hi = spans.get(r.run_id, (r.date_from, r.date_to))
            spans[r.run_id] = min(lo, r.date_from), max(hi, r.date_to)
    before = orders_from - timedelta(days=1)
    reach = sorted((-min(hi, before).toordinal(), lo, run_id)
                   for run_id, (lo, hi) in spans.items() if lo <= before)
    found = {}
    for result in _crossborder_results(
            s, company_id, [run_id for _, _, run_id in reach[:_EARLIER_FILES]]):
        found.update({o["ref"][:128]: _date(o["date"]) for o in result.get("orders") or []})
    return found


def _beyond_the_orders_file(s, company_id, previous, sightings, items, start):
    """Keys of 三流合一 problems this run cannot speak about, because the order is older than
    its orders file. Each file is cut by its own dates, so papers outlive their order in
    a rolling export. That covers
      - a known problem dated before the window: it leaves the window like any other, or
        stays closed;
      - a 缺流 that would be new (or reopened) when the order was in an earlier upload and
        has only left the range, or, if no upload had it, when the engine cannot rule out
        an older order. An order that vanished from inside the range is a problem."""
    absent = {k: v for k, v in sightings.items() if v["orders_from"]}
    earlier = (_earlier_orders(s, company_id, previous,
                               min(v["orders_from"] for v in absent.values()))
               if absent else {})
    beyond = set()
    for key, sight in absent.items():
        item = items.get(key)
        if item is not None and item.event_date and start and item.event_date < start:
            beyond.add(key)
        elif sight["cause"] == "缺流" and (item is None or item.state == ITEM_CLOSED_BY_DATA):
            ordered = earlier.get(sight["ref"])
            if (ordered < sight["orders_from"] if ordered
                    else sight["order"] == "maybe_earlier"):
                beyond.add(key)
    return beyond


def _shown(source_kind, item, roles):
    """Could an upload with these files show this problem at all? 退税 runs without its 收汇
    file, and then no export is listed as unpaid, which does not mean it was paid."""
    return source_kind != "rebate" or rebate_engine.SHOWN_BY.get(item.cause, set()) <= roles


def _held(result):
    """What one 三流合一 or 退税 upload held: ({ref: date} of its orders or exports,
    {ref: kinds of paper} that came for orders its files do not have)."""
    return ({o["ref"][:128]: _date(o["date"]) for o in result.get("orders") or []},
            {ref[:128]: set(roles) for ref, roles in (result.get("arrived") or {}).items()})


def _answered(sight, uploads):
    """Did one of these uploads have the waiting order itself, and so judge it, or the
    papers it was waiting for?"""
    return any(sight["ref"] in orders or sight["missing"] <= papers.get(sight["ref"], set())
               for orders, papers in uploads)


def _left_waiting(s, company_id, source_kind, result, windows, reach):
    """{key: sighting} of orders an earlier upload left waiting for their papers and no
    upload since has answered, now that the orders file starts after them: no file will
    judge them, so they are raised. Files that overlap by more than the usual delay never
    leave any. It looks back a few uploads, since one that looks cut off raises nothing."""
    since = [_held(result)]
    start = min(since[0][0].values(), default=None)
    left = {}
    if start is None or reach is None:
        return left
    for _, run_id, _, _ in reversed([w for w in windows if w[0] <= reach][-_EARLIER_FILES:]):
        for stored in _crossborder_results(s, company_id, [run_id]):
            left.update(
                (key, sight) for key, sight in
                _sightings(source_kind, stored.get("exceptions") or [], "", []).items()
                if sight["waiting"] and sight["event_date"] and sight["event_date"] < start
                and not _answered(sight, since))
            since.append(_held(stored))
    return left


def _papers_came(s, company_id, source_kind, previous, result, items):
    """Those of `items` whose missing papers are in this upload, although their order is too
    old to be in it. What an item was missing is read from the upload that last listed it
    (or, for an order left waiting, one of the few before that)."""
    papers = _held(result)[1]
    earlier = sorted({r.run_id for r in previous})
    listed, came = {}, []
    for item in items:
        if item.ref not in papers:
            continue
        seen = [r for r in earlier if r <= (item.last_seen_run_id or 0)]
        for run_id in reversed(seen[-1 - _EARLIER_FILES:]):
            if run_id not in listed:
                listed[run_id] = {}
                for stored in _crossborder_results(s, company_id, [run_id]):
                    listed[run_id] = _sightings(source_kind, stored.get("exceptions") or [],
                                                "", [])
            sight = listed[run_id].get(item.item_key)
            if sight is not None:
                if sight["missing"] and sight["missing"] <= papers[item.ref]:
                    came.append(item)
                break
    return came


# ---------------------------------------------------------------------------
# Ingest
# ---------------------------------------------------------------------------
def _event(s, item, kind, *, run_id=None, amount=None, actor="system", note=None, now=None):
    s.add(OperatorItemEvent(
        item_id=item.id, company_id=item.company_id, run_id=run_id, at=now or datetime.utcnow(),
        kind=kind, amount=amount, actor=actor, note=note))


def _held_note(s, item):
    """The JSON note of the item's latest `held` event: prev_state, end, reason."""
    ev = (s.query(OperatorItemEvent)
          .filter_by(item_id=item.id, company_id=item.company_id, kind=EV_HELD)
          .order_by(OperatorItemEvent.id.desc()).first())
    try:
        return json.loads(ev.note) if ev and ev.note else {}
    except ValueError:
        return {}


def _restore_state(s, item):
    """The state an item goes back to when a held closure is released."""
    prev = _held_note(s, item).get("prev_state")
    return prev if prev in ITEM_STATES and prev not in (ITEM_HELD, ITEM_CLOSED_BY_DATA) \
        else ITEM_OPEN


def _snoozed_amount(s, item):
    ev = (s.query(OperatorItemEvent)
          .filter_by(item_id=item.id, company_id=item.company_id, kind=EV_SNOOZED)
          .order_by(OperatorItemEvent.id.desc()).first())
    return ev.amount if ev is not None and ev.amount is not None else item.amount_now


def _speaks_after(item, end, run_id):
    """May a run whose coverage ends at `end` change this item? last_covered_to is the
    coverage end of the newest run that spoke about the item (saw it, closed it or put it
    out of window). An older file never overrides a newer one; on a tie the later
    upload wins."""
    lct = item.last_covered_to
    if lct is None or end is None:
        return True
    if end != lct:
        return end > lct
    return int(run_id) > int(item.last_seen_run_id or 0)


def _apply_sighting(s, item, sight, *, run_id, end, account_id, now, growth):
    """Update one existing item a run contains. Returns the counter it falls under."""
    lct = item.last_covered_to
    if end is not None and lct is not None and end < lct:
        return "older"          # an older file uploaded late: it changes nothing here
    amount, old = sight["amount"], item.amount_now if item.amount_now is not None else _ZERO
    changed = abs(amount - old) >= _CENT
    grew = abs(amount) > abs(old)
    cause_changed = bool(sight["cause"]) and sight["cause"] != item.cause
    prior_cause = item.cause

    kind, counter, notes = EV_SEEN, "seen", []
    if item.state == ITEM_CLOSED_BY_DATA:
        item.state, item.closed_at = ITEM_OPEN, None
        kind, counter = EV_REOPENED, "reopened"
        notes.append("已关闭的事项再次出现")
    elif item.state == ITEM_DECIDED and grew:
        item.state = ITEM_OPEN
        kind, counter = EV_REOPENED, "reopened"
        notes.append("金额增加，重新打开已处理事项")
    elif item.state == ITEM_OUT_OF_WINDOW:
        item.state = ITEM_OPEN
        notes.append("再次出现在上传文件中")
    elif item.state == ITEM_HELD:
        item.state, item.held_by_run_id = _restore_state(s, item), None
        notes.append("暂缓关闭的事项再次出现，已撤回关闭")
    if kind == EV_SEEN:
        if changed:
            kind, counter = EV_AMOUNT, "changed"
        elif cause_changed:
            kind = EV_CAUSE
    if cause_changed:
        notes.append(f"原因：{prior_cause or '—'} → {sight['cause']}")

    woke = None
    if item.state == ITEM_SNOOZED and grew:
        base = _snoozed_amount(s, item)
        if base is not None and abs(amount) > abs(base) * (Decimal(1) + Decimal(str(growth))):
            item.state, item.snooze_until = ITEM_OPEN, None
            woke = f"金额较暂缓时增加超过 {growth:.0%}"

    item.amount_now = amount
    if sight["cause"]:
        item.cause = sight["cause"]
    item.severity = sight["severity"] or item.severity
    item.ref = sight["ref"] or item.ref
    item.event_date = sight["event_date"] or item.event_date
    item.deadline = sight["deadline"] or item.deadline
    item.currency = sight["currency"] or item.currency
    item.account_id = account_id or item.account_id
    item.last_seen_run_id, item.last_seen_at = run_id, now
    if end is not None:
        item.last_covered_to = end if lct is None else max(lct, end)
    if sight["row_ref"]:
        item.latest_row_ref = sight["row_ref"]
    _event(s, item, kind, run_id=run_id, amount=amount, now=now,
           note="；".join(notes) or None)
    if woke:
        _event(s, item, EV_WOKE, run_id=run_id, amount=amount, now=now, note=woke)
    return counter


def ingest_run(company_id, run_id, source_kind, result, *, account_id=None, scope=None,
               now=None):
    """Turn one engine run's exceptions into lasting items, in one transaction.

    Does nothing the second time for the same run_id, and nothing for a file uploaded
    twice. Returns an outcome dict: status (ingested | already_ingested | same_file |
    skipped) and counts: new, seen, changed, reopened, closed, held, out_of_window,
    unproven (problems outside the run's window or older than its orders file, not
    created), waiting (orders whose papers may still be on their way, not created), older
    (what an older file uploaded late could not change or add), plus the cut-off `flags`
    and `same_as_run`."""
    if not company_id or not run_id or not result:
        return {"status": "skipped"}
    if source_kind not in ITEM_SOURCES:
        raise ValueError(f"unknown source_kind: {source_kind!r}")
    if source_kind == "settlement" and scope is None:
        scope = (result.get("summary") or {}).get("platform") or ""
    if source_kind == "cash":
        exceptions = _cash_exceptions(result)
        coverage = {"kind": COVERAGE_COMPLETE, "as_of": _cash_as_of(result), "files": []}
    else:
        exceptions = [e for e in (result.get("exceptions") or []) if isinstance(e, dict)]
        coverage = result.get("coverage") or {}
    for attempt in range(2):
        try:
            return _ingest(company_id, run_id, source_kind, result, exceptions, coverage,
                           account_id=account_id, scope=scope or "",
                           now=now or datetime.utcnow())
        except IntegrityError:
            if attempt:     # a concurrent ingest created the same item: retry once
                raise
    return {"status": "skipped"}


def _ingest(company_id, run_id, source_kind, result, exceptions, coverage, *, account_id,
            scope, now):
    kind, start, end = run_window(source_kind, coverage)
    # How recent the run is. A file cannot cover days after its upload, so one mistyped
    # future date must not outrank every later upload. The window itself keeps its dates.
    today = _business_date(now)
    reach = min(end, today) if end is not None else None
    prefix = _scope_prefix(source_kind, scope)
    out = {"status": "ingested", "source_kind": source_kind, "run_id": run_id,
           "window": [_iso(start), _iso(end)], "new": 0, "seen": 0, "changed": 0,
           "reopened": 0, "closed": 0, "held": 0, "out_of_window": 0, "unproven": 0,
           "waiting": 0, "older": 0, "flags": [], "same_as_run": None}
    with db.session_scope() as s:
        if (s.query(OperatorItemEvent.id)
                .filter_by(company_id=company_id, run_id=run_id).first()) is not None:
            out["status"] = "already_ingested"
            return out
        previous = (_previous_coverage(s, company_id, run_id, source_kind, scope)
                    if source_kind != "cash" else [])
        same = _same_file_run(previous, coverage)
        if same is not None:
            out.update(status="same_file", same_as_run=same)
            return out
        flags = _cutoff_flags(previous, coverage)
        out["flags"] = flags

        items = {it.item_key: it for it in
                 (s.query(OperatorItem)
                  .filter_by(company_id=company_id, source_kind=source_kind)
                  .with_for_update().all())
                 if it.item_key.startswith(prefix)}
        unclosed_before = sum(1 for it in items.values() if it.state != ITEM_CLOSED_BY_DATA)
        sightings = _sightings(source_kind, exceptions, scope,
                               _row_refs(s, company_id, run_id, source_kind, len(exceptions)))
        growth = config.operator_snooze_growth()
        windows = _windows(previous, source_kind, today)
        newer = [w for w in windows if reach is not None and w[0] > reach]
        left = ({k: v for k, v in _left_waiting(s, company_id, source_kind, result, windows,
                                                reach).items() if k not in items}
                if source_kind in CROSSBORDER_KINDS and not newer and not flags else {})
        for key in _beyond_the_orders_file(s, company_id, previous, sightings, items, start):
            del sightings[key]
            out["unproven"] += 1
        waiting = [k for k, v in sightings.items() if v["waiting"] and k not in items]
        if waiting and newer:   # an old file: those uploaded since may have the answer
            since = [_held(r) for r in _crossborder_results(
                s, company_id, [w[1] for w in newer[:_EARLIER_FILES]])]
            waiting = [k for k in waiting if _answered(sightings[k], since)]
        else:                   # a deadline near the end of the files does not wait
            waiting = [k for k in waiting
                       if not is_due(source_kind, sightings[k]["deadline"], reach or today)]
        for key in waiting:
            del sightings[key]
            out["older" if newer else "waiting"] += 1

        def create(key, sight, *, too_old=None):
            """A new item, open, or out of window when it is `too_old` (the reason)."""
            item = OperatorItem(
                company_id=company_id, account_id=account_id, source_kind=source_kind,
                item_key=key, key_strength=sight["strength"], cause=sight["cause"],
                ref=sight["ref"] or None, severity=sight["severity"],
                event_date=sight["event_date"], deadline=sight["deadline"],
                amount_first=sight["amount"], amount_now=sight["amount"],
                currency=sight["currency"], state=ITEM_OUT_OF_WINDOW if too_old else ITEM_OPEN,
                first_seen_run_id=run_id, last_seen_run_id=run_id,
                first_seen_at=now, last_seen_at=now, last_covered_to=reach,
                latest_row_ref=sight["row_ref"])
            s.add(item)
            s.flush()
            items[key] = item
            _event(s, item, EV_NEW, run_id=run_id, amount=sight["amount"], now=now)
            out["new"] += 1
            if too_old:
                _event(s, item, EV_OUT, run_id=run_id, amount=item.amount_now, now=now,
                       note=too_old)
                out["out_of_window"] += 1

        for key, sight in sightings.items():
            weak = sight["strength"] == ITEM_KEY_WEAK
            if weak and flags:
                continue        # an aggregate over a suspect file: leave the item as it is
            item = items.get(key)
            if item is not None:
                out[_apply_sighting(s, item, sight, run_id=run_id, end=reach,
                                    account_id=account_id, now=now, growth=growth)] += 1
                continue
            d = sight["event_date"]
            if flags or (kind == COVERAGE_RANGE and not weak and d is not None
                         and (start is None or not (start <= d <= end))):
                # Not proven yet. Dated outside the window every file reaches: one file
                # may simply not reach that day (a ledger a day ahead of the platform, an
                # export cut off part-way). Or the run's file looks cut off, and rows
                # missing from one side read as problems on the other. Created by a later
                # run that shows it within its window, if it is still there.
                out["unproven"] += 1
                continue
            if newer and (weak or d is None or any(
                    k == COVERAGE_COMPLETE or n_start <= d <= n_end
                    for n_end, _, k, n_start in newer)):
                out["older"] += 1   # a newer file covers it and does not have it: solved
                continue
            # With newer files, an old month uploaded late: older than they reach.
            create(key, sight, too_old="早于更新的文件的覆盖范围" if newer else None)
        for key, sight in left.items():
            create(key, sight, too_old="已早于本次文件的起始日期，仍未见到所缺的单证或收汇")

        if source_kind in CROSSBORDER_KINDS:
            for item in _papers_came(s, company_id, source_kind, previous, result, [
                    it for it in items.values()
                    if it.item_key not in sightings and it.state != ITEM_CLOSED_BY_DATA
                    and _speaks_after(it, reach, run_id)]):
                _close(s, item, run_id=run_id, end=reach, now=now,
                       note=f"第 {run_id} 次上传的文件里已有所缺的单证或收汇")
                out["closed"] += 1

        if end is None:
            return out
        roles = {f.get("role") for f in coverage.get("files") or []}
        candidates, leaving = [], []
        for item in items.values():
            if (item.item_key in sightings or item.state == ITEM_CLOSED_BY_DATA
                    or item.first_seen_run_id == run_id
                    or not _speaks_after(item, reach, run_id)):
                continue
            if item.key_strength == ITEM_KEY_WEAK or kind == COVERAGE_COMPLETE:
                if not (item.key_strength == ITEM_KEY_WEAK and flags):
                    candidates.append(item)
                continue
            d = item.event_date
            if d is None or start is None:
                continue        # cannot be placed in time: only the seller closes it
            if start <= d <= end:
                if _shown(source_kind, item, roles):
                    candidates.append(item)
            elif d < start and item.state == ITEM_OPEN and not flags:
                leaving.append(item)

        for item in leaving:
            item.state = ITEM_OUT_OF_WINDOW
            item.last_covered_to = reach
            _event(s, item, EV_OUT, run_id=run_id, amount=item.amount_now, now=now,
                   note=f"早于第 {run_id} 次上传的覆盖起点 {start.isoformat()}")
            out["out_of_window"] += 1

        mass = (len(candidates) >= config.operator_hold_min()
                and len(candidates) >= config.operator_hold_fraction() * max(unclosed_before, 1))
        if candidates and (flags or mass):
            reason = ("文件行数明显少于上一份同类文件，可能不完整" if flags
                      else f"本次上传将关闭 {len(candidates)} 项，超过未关闭事项的一半")
            for item in candidates:
                if item.state == ITEM_HELD:
                    continue    # already waiting in an earlier batch
                note = json.dumps({"prev_state": item.state, "end": reach.isoformat(),
                                   "reason": reason}, ensure_ascii=False)
                item.state, item.held_by_run_id = ITEM_HELD, run_id
                _event(s, item, EV_HELD, run_id=run_id, amount=item.amount_now, now=now,
                       note=note)
                out["held"] += 1
            return out

        for item in candidates:
            _close(s, item, run_id=run_id, end=reach, now=now,
                   note=f"第 {run_id} 次上传覆盖至 {end.isoformat()}，已不含此项")
            out["closed"] += 1
    return out


def _close(s, item, *, run_id, end, now, actor="system", note=None):
    item.state, item.closed_at, item.held_by_run_id = ITEM_CLOSED_BY_DATA, now, None
    if end is not None:
        item.last_covered_to = end if item.last_covered_to is None \
            else max(item.last_covered_to, end)
    _event(s, item, EV_CLOSED, run_id=run_id, amount=item.amount_now, actor=actor,
           note=note, now=now)


def describe(outcome):
    """One plain line for the run's activity feed, or "" when there is nothing to say."""
    if not outcome:
        return ""
    status = outcome.get("status")
    if status == "same_file":
        return (f"本次文件与第 {outcome.get('same_as_run')} 次上传完全相同，"
                "持续跟踪的事项没有变化。")
    if status != "ingested":
        return ""
    parts = [f"{label} {outcome[k]} 项" for k, label in
             (("new", "新增"), ("changed", "金额变化"), ("reopened", "重新出现"),
              ("seen", "仍未解决"), ("closed", "已由数据确认解决"),
              ("out_of_window", "超出本次文件覆盖范围")) if outcome.get(k)]
    line = ("持续跟踪：" + "，".join(parts) + "。") if parts else ""
    if outcome.get("waiting"):
        line += f"另有 {outcome['waiting']} 笔订单的单证或收汇可能仍在路上，暂未列入。"
    if outcome.get("held"):
        line += (f"另有 {outcome['held']} 项看起来已解决，但本次上传可能不完整，"
                 "已暂缓关闭，等你确认。")
    return line


# ---------------------------------------------------------------------------
# The seller's actions (each one an event with actor "user")
# ---------------------------------------------------------------------------
def _owned(s, company_id, item_id):
    if not company_id or not item_id:
        return None
    return (s.query(OperatorItem)
            .filter_by(id=item_id, company_id=company_id).with_for_update().one_or_none())


def decide(company_id, item_id, decision, *, now=None):
    """Record the seller's decision. The item stays decided until data closes it or its
    amount grows. None when the item is missing, another company's, or closed."""
    now = now or datetime.utcnow()
    with db.session_scope() as s:
        item = _owned(s, company_id, item_id)
        if item is None or item.state == ITEM_CLOSED_BY_DATA:
            return None
        item.state, item.decision, item.decided_at = ITEM_DECIDED, str(decision)[:48], now
        item.held_by_run_id, item.snooze_until = None, None
        _event(s, item, EV_DECIDED, amount=item.amount_now, actor="user", now=now,
               note=item.decision)
        return _item_dict(item)


def snooze(company_id, item_id, days, *, today=None, now=None):
    """Hide an item for `days` (1-30). It wakes when the date passes, its amount grows by
    more than operator_snooze_growth(), or, if it would sleep past its deadline, once that
    is within operator_deadline_days(). Snoozed when the deadline is that close already, it
    sleeps until the day before it at most (the deadline itself on the last day)."""
    days = int(days)
    if not 1 <= days <= 30:
        raise ValueError("snooze days must be between 1 and 30")
    today, now = today or business_today(), now or datetime.utcnow()
    with db.session_scope() as s:
        item = _owned(s, company_id, item_id)
        if item is None or item.state in (ITEM_CLOSED_BY_DATA, ITEM_HELD):
            return None
        until, deadline = today + timedelta(days=days), _deadline(item)
        if deadline and today < deadline <= today + timedelta(
                days=config.operator_deadline_days()):
            until = min(until, max(deadline - timedelta(days=1), today + timedelta(days=1)))
        item.state, item.snooze_until = ITEM_SNOOZED, until
        _event(s, item, EV_SNOOZED, amount=item.amount_now, actor="user", now=now,
               note=f"至 {item.snooze_until.isoformat()}")
        return _item_dict(item)


def wake_due(company_id, *, today=None, now=None):
    """Wake snoozed items whose date has passed or whose deadline is now close.
    Returns how many woke."""
    if not company_id:
        return 0
    today, now = today or business_today(), now or datetime.utcnow()
    soon = today + timedelta(days=config.operator_deadline_days())
    woke = 0
    with db.session_scope() as s:
        for item in (s.query(OperatorItem)
                     .filter_by(company_id=company_id, state=ITEM_SNOOZED).all()):
            if item.snooze_until is not None and item.snooze_until <= today:
                note = "暂缓到期"
            elif (deadline := _deadline(item)) and today < deadline <= soon \
                    and (item.snooze_until or date.max) > deadline:
                note = f"截止日期 {deadline.isoformat()} 临近"
            else:
                continue
            item.state, item.snooze_until = ITEM_OPEN, None
            _event(s, item, EV_WOKE, amount=item.amount_now, now=now, note=note)
            woke += 1
    return woke


def confirm_held(company_id, batch_run_id, *, now=None):
    """The seller confirms a held batch: close every item still held by that run."""
    now = now or datetime.utcnow()
    closed = 0
    with db.session_scope() as s:
        for item in (s.query(OperatorItem)
                     .filter_by(company_id=company_id, state=ITEM_HELD,
                                held_by_run_id=batch_run_id).with_for_update().all()):
            end = _date(_held_note(s, item).get("end"))
            _close(s, item, run_id=batch_run_id, end=end, now=now, actor="user",
                   note=f"确认第 {batch_run_id} 次上传的关闭")
            closed += 1
    return closed


def reject_held(company_id, batch_run_id, *, now=None):
    """The seller rejects a held batch: every item goes back to the state it had."""
    now = now or datetime.utcnow()
    released = 0
    with db.session_scope() as s:
        for item in (s.query(OperatorItem)
                     .filter_by(company_id=company_id, state=ITEM_HELD,
                                held_by_run_id=batch_run_id).with_for_update().all()):
            item.state, item.held_by_run_id = _restore_state(s, item), None
            _event(s, item, EV_RELEASED, run_id=None, amount=item.amount_now, actor="user",
                   now=now, note=f"不采纳第 {batch_run_id} 次上传的关闭")
            released += 1
    return released


def undo_close(company_id, item_id, *, now=None):
    """Reverse an automatic closure in one click. The next upload that still lacks the
    item may close it again; that closure is a new event naming that upload."""
    now = now or datetime.utcnow()
    with db.session_scope() as s:
        item = _owned(s, company_id, item_id)
        if item is None or item.state != ITEM_CLOSED_BY_DATA:
            return None
        item.state, item.closed_at = ITEM_OPEN, None
        _event(s, item, EV_REOPENED, amount=item.amount_now, actor="user", now=now,
               note="撤销自动关闭")
        return _item_dict(item)


def decide_from_worklist(company_id, table, row_id, label, *, now=None):
    """Keep the lasting item in step with a classify done on an old worklist page: the
    unclosed item whose newest worklist row is `<table>:<row_id>` takes the label as the
    seller's decision. None when no item points at that row (an older run's row, or a
    problem that is not tracked)."""
    if not company_id or not row_id or not label or table not in \
            {t for _, t in _WORKLISTS.values()}:
        return None
    with db.session_scope() as s:
        item = (s.query(OperatorItem)
                .filter_by(company_id=company_id, latest_row_ref=f"{table}:{int(row_id)}")
                .filter(OperatorItem.state != ITEM_CLOSED_BY_DATA)
                .order_by(OperatorItem.id.desc()).first())
        item_id = item.id if item is not None else None
    return decide(company_id, item_id, label, now=now) if item_id else None


def held_batches(company_id):
    """Closures waiting for the seller, one batch per upload that held them, newest first:
    {run_id, source_kind, reason, end, item_ids}."""
    if not company_id:
        return []
    batches = {}
    with db.session_scope() as s:
        for item in (s.query(OperatorItem)
                     .filter_by(company_id=company_id, state=ITEM_HELD)
                     .order_by(OperatorItem.id.asc()).all()):
            b = batches.get(item.held_by_run_id)
            if b is None:
                note = _held_note(s, item)
                b = batches[item.held_by_run_id] = {
                    "run_id": item.held_by_run_id, "source_kind": item.source_kind,
                    "reason": note.get("reason") or "", "end": note.get("end"),
                    "item_ids": []}
            b["item_ids"].append(item.id)
    return sorted(batches.values(), key=lambda b: -(b["run_id"] or 0))


def changes_since(company_id, since):
    """What the data changed after `since` (naive UTC), one entry per item, newest first:
    {item_id, change, at, run_id, note}. change is resolved (closed by data and still
    closed), new, reopened or worse (its amount grew). The seller's own clicks are not
    news to the seller, so only system events count."""
    if not company_id or since is None:
        return []
    with db.session_scope() as s:
        events = {}
        for e in (s.query(OperatorItemEvent)
                  .filter(OperatorItemEvent.company_id == company_id,
                          OperatorItemEvent.at > since, OperatorItemEvent.actor == "system")
                  .order_by(OperatorItemEvent.id.asc()).all()):
            events.setdefault(e.item_id, []).append(e)
        if not events:
            return []
        ids = list(events)
        items = {it.id: it for it in (s.query(OperatorItem)
                                      .filter(OperatorItem.company_id == company_id,
                                              OperatorItem.id.in_(ids)).all())}
        before = {}
        for e in (s.query(OperatorItemEvent)
                  .filter(OperatorItemEvent.company_id == company_id,
                          OperatorItemEvent.item_id.in_(ids), OperatorItemEvent.at <= since,
                          OperatorItemEvent.amount.isnot(None))
                  .order_by(OperatorItemEvent.id.asc()).all()):
            before[e.item_id] = e.amount
        out = []
        for item_id, evs in events.items():
            item = items.get(item_id)
            if item is None:
                continue
            by_kind = {}
            for e in evs:
                by_kind[e.kind] = e      # the latest of each kind
            if item.state == ITEM_CLOSED_BY_DATA and EV_CLOSED in by_kind:
                change, ev = "resolved", by_kind[EV_CLOSED]
            elif EV_NEW in by_kind:
                change, ev = "new", by_kind[EV_NEW]
            elif EV_REOPENED in by_kind:
                change, ev = "reopened", by_kind[EV_REOPENED]
            elif (item_id in before and item.amount_now is not None
                  and abs(item.amount_now) > abs(before[item_id])):
                change, ev = "worse", by_kind.get(EV_AMOUNT) or evs[-1]
            else:
                continue
            out.append({"item_id": item_id, "change": change, "at": _iso(ev.at),
                        "run_id": ev.run_id, "note": ev.note or "",
                        "amount_before": _f(before.get(item_id))})
    out.sort(key=lambda c: (c["at"] or "", c["item_id"]), reverse=True)
    return out


# ---------------------------------------------------------------------------
# Reading, freshness and ranking
# ---------------------------------------------------------------------------
def _f(value):
    return float(value) if value is not None else None


def _deadline(item):
    """The item's deadline. A 退税 payment listed before deadlines were recorded gets it from
    its export date: once out of the files no upload would ever add it."""
    if item.deadline is None and item.source_kind == "rebate" \
            and item.cause == rebate_engine.CAUSE_UNPAID:
        return rebate_engine.payment_deadline(item.event_date)
    return item.deadline


def _item_dict(it):
    return {
        "id": it.id, "source_kind": it.source_kind, "item_key": it.item_key,
        "key_strength": it.key_strength, "cause": it.cause or "", "ref": it.ref or "",
        "severity": it.severity or "", "event_date": _iso(it.event_date),
        "deadline": _iso(_deadline(it)), "amount_first": _f(it.amount_first),
        "amount_now": _f(it.amount_now), "currency": it.currency, "state": it.state,
        "first_seen_run_id": it.first_seen_run_id, "last_seen_run_id": it.last_seen_run_id,
        "held_by_run_id": it.held_by_run_id,
        "first_seen_at": _iso(it.first_seen_at), "last_seen_at": _iso(it.last_seen_at),
        "closed_at": _iso(it.closed_at), "last_covered_to": _iso(it.last_covered_to),
        "snooze_until": _iso(it.snooze_until), "decision": it.decision or "",
        "decided_at": _iso(it.decided_at), "latest_row_ref": it.latest_row_ref,
    }


def list_items(company_id, *, states=None, source_kind=None):
    """An account's lasting items (optionally some states / one source), oldest first."""
    if not company_id:
        return []
    with db.session_scope() as s:
        q = s.query(OperatorItem).filter_by(company_id=company_id)
        if source_kind:
            q = q.filter_by(source_kind=source_kind)
        if states:
            q = q.filter(OperatorItem.state.in_(tuple(states)))
        return [_item_dict(it) for it in q.order_by(OperatorItem.id.asc()).all()]


def get_item(company_id, item_id):
    with db.session_scope() as s:
        it = (s.query(OperatorItem)
              .filter_by(id=item_id, company_id=company_id).one_or_none()) if item_id else None
        return _item_dict(it) if it is not None else None


def item_history(company_id, item_id):
    """The item's events, oldest first (empty if not this company's item)."""
    if not company_id or not item_id:
        return []
    with db.session_scope() as s:
        rows = (s.query(OperatorItemEvent)
                .filter_by(company_id=company_id, item_id=item_id)
                .order_by(OperatorItemEvent.id.asc()).all())
        return [{"id": e.id, "run_id": e.run_id, "at": _iso(e.at), "kind": e.kind,
                 "amount": _f(e.amount), "actor": e.actor, "note": e.note or ""}
                for e in rows]


def source_freshness(company_id, *, today=None):
    """{source_kind: {latest_upload, stale}} from each source's latest upload. A source
    older than operator_stale_days() is stale: its items are shown as stale."""
    if not company_id:
        return {}
    today = today or business_today()
    limit = config.operator_stale_days()
    latest = {}
    with db.session_scope() as s:
        for r in (s.query(UploadCoverage.source_kind, UploadCoverage.created_at)
                  .filter_by(company_id=company_id).all()):
            d = _business_date(r.created_at)
            if d and (r.source_kind not in latest or d > latest[r.source_kind]):
                latest[r.source_kind] = d
        for (created,) in (s.query(CashPositionReport.created_at)
                           .filter_by(company_id=company_id).all()):
            d = _business_date(created)
            if d and ("cash" not in latest or d > latest["cash"]):
                latest["cash"] = d
    return {k: {"latest_upload": v.isoformat(), "stale": (today - v).days > limit}
            for k, v in latest.items()}


def is_due(source_kind, deadline, today):
    """Is this deadline close enough to act on, or already past?"""
    deadline = _date(deadline)
    days = (config.operator_tax_deadline_days() if source_kind == "rebate"
            else config.operator_deadline_days())
    return deadline is not None and deadline <= today + timedelta(days=days)


def due_now(item, today):
    """`is_due` for a listed item. One older than the files reach counts only if it was listed
    before its deadline: an old month uploaded later cannot tell how that deadline ended."""
    if not is_due(item["source_kind"], item["deadline"], today):
        return False
    return item["state"] != ITEM_OUT_OF_WINDOW or _business_date(
        datetime.fromisoformat(item["first_seen_at"])) <= _date(item["deadline"])


def rank_items(items, *, today=None, threshold=None, deadline_days=None, fx_to_cny=None):
    """Order item dicts for the morning page: tier, then money at stake, then age.

    Tier 1: a deadline or cash crunch within deadline_days (by default as `is_due` says
    for its source), or already past.
    Tier 2: at least `threshold` in CNY. Tier 3: everything else.
    Money is converted to CNY for ordering only (fx_to_cny: currency -> rate; a currency
    without a rate counts at face value). Never sums amounts across items or sources.
    Returns new dicts with `tier` and `rank` added."""
    today = today or business_today()
    threshold = config.operator_amount_threshold() if threshold is None else threshold
    rates = {str(k).upper(): float(v) for k, v in (fx_to_cny or {}).items()}

    def at_stake(it):
        rate = rates.get(str(it.get("currency") or "CNY").upper(), 1.0)
        return abs(float(it.get("amount_now") or 0)) * rate

    def tier(it):
        deadline = _date(it.get("deadline"))
        if (is_due(it.get("source_kind"), deadline, today) if deadline_days is None
                else deadline and deadline <= today + timedelta(days=deadline_days)):
            return 1
        return 2 if at_stake(it) >= threshold else 3

    def age(it):
        return _date(it.get("event_date")) or _date(it.get("first_seen_at")) or date.max

    ranked = [dict(it, tier=tier(it)) for it in items]
    ranked.sort(key=lambda it: (it["tier"], -at_stake(it), age(it), it.get("id") or 0))
    for i, it in enumerate(ranked, 1):
        it["rank"] = i
    return ranked


def counts_by_source(items):
    """How many items each source has. The page shows this instead of a money total,
    because one order can appear in 对账, 三流合一 and 退税 at once."""
    counts = {}
    for it in items:
        counts[it["source_kind"]] = counts.get(it["source_kind"], 0) + 1
    return counts
