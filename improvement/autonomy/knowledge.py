"""Append-only project knowledge with deterministic IDs and privacy checks."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import threading

ROOT = Path(__file__).resolve().parents[2]
PATH = ROOT / "improvement" / "knowledge" / "records.jsonl"
KINDS = {"finding", "opportunity", "decision", "lesson", "cycle", "report",
         "research", "audit"}
TRUST = {"internal", "synthetic", "untrusted-external"}
_LOCK = threading.Lock()
_SECRET_VALUE = re.compile(
    r"(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}"
    r"|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----)")
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_SECRET_KEYS = re.compile(r"(password|passwd|secret|api[_-]?key|access[_-]?token|"
                          r"private[_-]?key|refresh[_-]?token)", re.I)


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _assert_safe(record):
    def walk(value, key_name=""):
        if key_name and _SECRET_KEYS.search(key_name):
            raise ValueError("Knowledge record contains a secret-like key")
        if isinstance(value, dict):
            for key, item in value.items():
                walk(item, str(key))
        elif isinstance(value, list):
            for item in value:
                walk(item, key_name)
        elif isinstance(value, str):
            text = value.strip()
            if _SECRET_VALUE.search(text):
                raise ValueError("Knowledge record contains a credential-like value")
            if _EMAIL.search(text):
                raise ValueError("Knowledge record contains an email address")
    walk(record)


def _base(record):
    """Fields that identify a record; timestamps and ids are excluded."""
    return {key: value for key, value in record.items() if key not in ("id", "created_at")}


def fingerprint(record):
    raw = json.dumps(_base(record), ensure_ascii=False, sort_keys=True,
                     separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def normalize(record):
    if not isinstance(record, dict):
        raise ValueError("Knowledge record must be a mapping")
    record = dict(record)
    if record.get("kind") not in KINDS:
        raise ValueError("Unknown knowledge kind")
    for key in ("source", "title", "summary"):
        if not isinstance(record.get(key), str) or not record[key].strip():
            raise ValueError("Knowledge record needs " + key)
    evidence = record.get("evidence", [])
    tags = record.get("tags", [])
    if not isinstance(evidence, list) or not all(isinstance(x, str) for x in evidence):
        raise ValueError("Knowledge evidence must be a list of strings")
    if not isinstance(tags, list) or not all(isinstance(x, str) for x in tags):
        raise ValueError("Knowledge tags must be a list of strings")
    record["evidence"] = evidence
    record["tags"] = tags
    try:
        confidence = float(record.get("confidence", 0.5))
    except (TypeError, ValueError):
        raise ValueError("Knowledge confidence must be a number")
    if not 0.0 <= confidence <= 1.0:
        raise ValueError("Knowledge confidence must be between 0 and 1")
    record["confidence"] = confidence
    trust = record.get("trust", "internal")
    if trust not in TRUST:
        raise ValueError("Unknown knowledge trust level")
    record["trust"] = trust
    record["id"] = fingerprint(record)[:16]
    record.setdefault("created_at", _now())
    _assert_safe(record)
    return record


def load(path=None):
    path = Path(path) if path is not None else PATH
    if not path.exists():
        return []
    records = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except ValueError as exc:
            raise ValueError("Corrupt knowledge record") from exc
        if not isinstance(record, dict):
            raise ValueError("Corrupt knowledge record")
        expected = fingerprint(record)[:16]
        if record.get("id") != expected:
            raise ValueError("Knowledge record id does not match content")
        records.append(record)
    return records


def append(record, path=None):
    """Append one record, deduped by content fingerprint. Returns (record, added)."""
    path = Path(path) if path is not None else PATH
    record = normalize(record)
    with _LOCK:
        existing = {item["id"]: item for item in load(path)}
        if record["id"] in existing:
            return existing[record["id"]], False
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    return record, True


def query(records, *, kind=None, tag=None):
    result = []
    for record in records:
        if kind is not None and record.get("kind") != kind:
            continue
        if tag is not None and tag not in (record.get("tags") or []):
            continue
        result.append(record)
    return result
