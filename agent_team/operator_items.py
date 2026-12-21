"""
operator_items.py — The daily operator's persistence (design doc: "Daily operator:
lasting items and the morning page").

Step 1 (this file today): record what each engine run's input files actually cover, in
`upload_coverage`. Step 2 adds the ingest that turns each run's exceptions into lasting
`operator_items` with an append-only `operator_item_events` history.

Pure persistence over plain dicts; never raises into a run (callers log and continue).
"""

from datetime import date

from . import db
from .models import COVERAGE_KINDS, COVERAGE_RANGE, UploadCoverage

# The engines whose results carry a `coverage` block, by the source_kind stored here.
SOURCE_KINDS = ("settlement", "ar", "threeflow", "rebate", "invoice", "vatexempt")


def _date(value):
    if isinstance(value, date):
        return value
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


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
