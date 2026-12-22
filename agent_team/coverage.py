"""
coverage.py — What each uploaded file actually covers, and when each problem happened.

The daily operator (docs: "Daily operator: lasting items and the morning page") keeps
one lasting record per problem across uploads. A problem may close by itself only when
a later file that COVERS its date no longer contains it, so every engine result carries:

  * `coverage` — per input file: its role, earliest and latest parsed row date, row
    count and a SHA-256 of the plaintext bytes. Dates come from the rows the engine
    parsed, never from the period label or the file name.
  * `event_date` on every exception — the date that places that problem in time
    (ISO string), or None for aggregate lines that have no single date.

Coverage kinds:
  * KIND_RANGE    — the file covers only date_from..date_to (对账, 三流合一, 退税, 发票审核,
                    无票免税). A problem dated outside that range is not proven gone.
  * KIND_COMPLETE — the file lists everything outstanding as of `as_of` (应收: sellers
                    export every unpaid invoice whatever its age).

Pure helpers except `read_table_with_digest`, which reads one upload. No DB, no LLM.
"""

import hashlib
from datetime import date, datetime

KIND_RANGE = "range"
KIND_COMPLETE = "complete"
KINDS = (KIND_RANGE, KIND_COMPLETE)
USUAL_SHARE = 0.95      # a paper is late once this share of its kind arrived in time


def iso(d):
    """date/datetime -> 'YYYY-MM-DD'; anything else (None, '') -> None."""
    if isinstance(d, datetime):
        return d.date().isoformat()
    if isinstance(d, date):
        return d.isoformat()
    return None


def role_coverage(role, rows, date_fields, *, file=None, row_count=None):
    """Coverage of one input file from its normalized rows.

    `date_fields` are the row keys holding parsed `date` values (the first non-empty
    one per row is used). `row_count` overrides len(rows) when the engine groups raw
    lines first (e.g. the Amazon adapter folds several export lines into one order):
    the raw count is what the cut-off-file check compares between uploads."""
    rows = [r for r in (rows or []) if isinstance(r, dict)]
    dates = []
    for r in rows:
        for f in date_fields:
            d = r.get(f)
            if isinstance(d, (date, datetime)):
                dates.append(d.date() if isinstance(d, datetime) else d)
                break
    return {
        "role": role,
        "file": file or "",
        "date_from": iso(min(dates)) if dates else None,
        "date_to": iso(max(dates)) if dates else None,
        "row_count": int(row_count if row_count is not None else len(rows)),
        "dated_rows": len(dates),
        "digest": None,
    }


def build(kind, files, *, as_of=None):
    """The `coverage` block an engine attaches to its result."""
    if kind not in KINDS:
        raise ValueError(f"unknown coverage kind: {kind!r}")
    return {
        "kind": kind,
        "as_of": iso(as_of) if not isinstance(as_of, str) else (as_of or None),
        "files": [f for f in (files or []) if f and f.get("row_count")],
    }


def attach_digests(result, digests_by_role):
    """Fill each coverage file's `digest` from {role: sha256}. Mutates + returns result."""
    cov = (result or {}).get("coverage") or {}
    for f in cov.get("files") or []:
        d = (digests_by_role or {}).get(f.get("role"))
        if d:
            f["digest"] = d
    return result


def stamp_event_dates(exceptions, rows_by_role, *, role_order, ref_fields=("ref",),
                      date_field="date"):
    """Set `event_date` on each exception from the first dated row sharing its ref.

    Roles are searched in `role_order` (the first role's date wins, so an order date is
    preferred over a later receipt date); within a role each row's `ref_fields` are
    indexed. An exception whose ref matches no dated row gets event_date None."""
    lookup = {}
    for role in role_order:
        for r in rows_by_role.get(role) or []:
            d = iso(r.get(date_field))
            if not d:
                continue
            for f in ref_fields:
                key = str(r.get(f) or "").strip()
                if key and key not in lookup:
                    lookup[key] = d
    for e in exceptions or []:
        key = str(e.get("ref") or "").strip()
        e["event_date"] = lookup.get(key) if key else None
    return exceptions


def finish_range_result(result, normalized, *, role_order, ref_fields,
                        extra_rows=None, date_field="date"):
    """The shared tail of the 跨境财务 evidence engines (三流合一 / 退税 / 发票审核 / 无票免税):
    stamp each exception's `event_date` and attach a date-range `coverage` block.

    `normalized` = {role: [canonical rows]} as the engine checked them. `extra_rows`
    (optional, {role: rows}) adds rows used only for dating — e.g. the 订单 leg 三流合一
    imported from 对账 — without counting them as an uploaded file."""
    dating = {role: list(normalized.get(role) or []) + list((extra_rows or {}).get(role) or [])
              for role in role_order}
    stamp_event_dates(result.get("exceptions"), dating, role_order=role_order,
                      ref_fields=ref_fields, date_field=date_field)
    result["coverage"] = build(KIND_RANGE, [
        role_coverage(role, normalized.get(role), (date_field,)) for role in role_order])
    return result


def follow_orders(result, orders, papers_by_role):
    """Measure how papers follow their order in one upload (三流合一: customs, invoice,
    receipt; 退税: the settled receipt of an export). Returns ({ref: order date},
    {role: {ref: [days after the order, …]}}).

    Also stores what a later upload needs to judge an order that has left the files:
    `result["orders"]`, the dated orders, and `result["arrived"]`, {ref: [roles]} of the
    papers whose order is not in these files."""
    placed, refs, delays, arrived = {}, set(), {}, {}
    for o in orders:
        if o.get("ref"):
            refs.add(o["ref"])
            if o.get("date"):
                placed.setdefault(o["ref"], o["date"])
    for role, rows in papers_by_role.items():
        for row in rows or []:
            ref, d = row.get("ref"), row.get("date")
            if ref and ref not in refs:
                roles = arrived.setdefault(ref, [])
                if role not in roles:
                    roles.append(role)
            elif d and ref in placed:
                delays.setdefault(role, {}).setdefault(ref, []).append((d - placed[ref]).days)
    result["orders"] = [{"ref": ref, "date": iso(d)} for ref, d in placed.items()]
    result["arrived"] = arrived
    return placed, delays


def newest_date(*row_lists):
    """The latest row date of a whole upload, or None. Waiting is counted up to it: when
    payments stop altogether their own file stops too, and that must not read as early."""
    return max((r["date"] for rows in row_lists for r in rows or [] if r.get("date")),
               default=None)


def may_still_arrive(ordered, newest, delays, roles):
    """Could each of these kinds of paper still arrive for an order of that date, at the
    usual delay for its kind? That is what USUAL_SHARE of the orders took, rounded down, so
    that one very late or mistyped payment does not hide a missing one for weeks. A kind
    that no order in the files has yet is missing, not on its way."""
    for role in roles:
        firsts = sorted(min(days) for days in delays.get(role, {}).values())
        if not firsts or (newest - ordered).days >= firsts[int(USUAL_SHARE * (len(firsts) - 1))]:
            return False
    return True


def read_files(files_by_role):
    """{role: (path, display) | path} -> ({role: raw records}, {role: sha256})."""
    records, digests = {}, {}
    for role, spec in (files_by_role or {}).items():
        path = spec[0] if isinstance(spec, (tuple, list)) else spec
        records[role], digests[role] = read_table_with_digest(path)
    return records, digests


def digest_bytes(data):
    return hashlib.sha256(data or b"").hexdigest()


def read_table_with_digest(path):
    """Read one upload like settlement_engine._read_table AND return the SHA-256 of
    its plaintext bytes (uploads may be Fernet-encrypted at rest, and Fernet output
    differs on every encryption, so the ciphertext can't identify a repeat upload)."""
    from . import crypto
    from .settlement_engine import _read_table
    try:
        digest = digest_bytes(crypto.read_plaintext(path))
    except Exception:  # noqa: BLE001 — a digest is optional; the read below reports errors
        digest = None
    return _read_table(path), digest
