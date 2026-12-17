"""Small transactional evidence log with an ordered digest chain per simulation."""
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import uuid

from .world import digest, encode, require

TERMINAL = {"completed", "cancelled", "interrupted", "blocked", "simulator_error"}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class History:
    def __init__(self, db):
        self.db = Path(db)
        self.db.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with self.conn() as con:
            con.executescript(
                """
                CREATE TABLE IF NOT EXISTS runs(
                  key TEXT PRIMARY KEY, started TEXT, updated TEXT, state TEXT, config TEXT,
                  seq INTEGER, head TEXT
                );
                CREATE TABLE IF NOT EXISTS events(
                  run TEXT, seq INTEGER, kind TEXT, payload TEXT, stamp TEXT, checksum TEXT,
                  PRIMARY KEY(run,seq)
                );
            """
            )

    @contextmanager
    def conn(self):
        db = sqlite3.connect(self.db, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def create(self, config):
        key = uuid.uuid4().hex[:16]
        stamp = now()
        with self.conn() as db:
            db.execute(
                "INSERT INTO runs VALUES(?,?,?,?,?,?,?)",
                (key, stamp, stamp, "queued", encode(config), 0, digest([key, stamp, config])),
            )
        return key

    def append(self, key, kind, payload):
        with self.conn() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM runs WHERE key=?", (key,)).fetchone()
            require(row and row["state"] not in TERMINAL, "closed run")
            seq = row["seq"] + 1
            stamp = now()
            h = digest([row["head"], seq, kind, payload, stamp])
            db.execute(
                "INSERT INTO events VALUES(?,?,?,?,?,?)", (key, seq, kind, encode(payload), stamp, h)
            )
            db.execute(
                "UPDATE runs SET seq=?,head=?,state=?,updated=? WHERE key=?",
                (
                    seq,
                    h,
                    payload.get("state", "running") if kind in ("finish", "control") else "running",
                    stamp,
                    key,
                ),
            )

    def index(self):
        with self.conn() as db:
            rows = db.execute(
                "SELECT * FROM runs ORDER BY started DESC,rowid DESC LIMIT 100"
            ).fetchall()
        return [dict(dict(r), config=json.loads(r["config"])) for r in rows]

    def recover(self):
        with self.conn() as db:
            keys = [
                r[0]
                for r in db.execute("SELECT key FROM runs WHERE state IN ('running','paused','queued')")
            ]
        for key in keys:
            self.append(
                key,
                "finish",
                dict(state="interrupted", verdict="INCONCLUSIVE", reasons=["Lost worker"]),
            )

    def read(self, key):
        with self.conn() as db:
            db.execute("BEGIN")
            row = db.execute("SELECT * FROM runs WHERE key=?", (key,)).fetchone()
            if row is None:
                raise KeyError(key)
            record = dict(row)
            record["config"] = json.loads(record["config"])
            head = digest([key, row["started"], record["config"]])
            seq, state, stamp = 0, "queued", row["started"]
            record.update(pairs=[], manifest=None, verdict=None, reasons=[], active=None)
            seen = set()
            for event in db.execute("SELECT * FROM events WHERE run=? ORDER BY seq", (key,)):
                seq += 1
                kind, payload, stamp = event["kind"], json.loads(event["payload"]), event["stamp"]
                head = digest([head, seq, kind, payload, stamp])
                require(event["seq"] == seq and event["checksum"] == head, "altered evidence")
                state = "running"
                if kind == "plan":
                    require(seq == 1, "duplicate manifest")
                    record["manifest"] = payload
                elif kind == "start":
                    record["active"] = payload
                elif kind == "pair":
                    require(
                        payload["id"] not in seen and record["active"] == payload["id"],
                        "unmatched case",
                    )
                    record["pairs"].append(payload)
                    seen.add(payload["id"])
                    record["active"] = None
                elif kind == "control":
                    state = payload["state"]
                elif kind == "finish":
                    state = payload["state"]
                    record.update(verdict=payload["verdict"], reasons=payload["reasons"], active=None)
                else:
                    raise ValueError("unrecognized event")
            require(
                (seq, head, state, stamp) == (row["seq"], row["head"], row["state"], row["updated"]),
                "inconsistent event log",
            )
            return record
