"""SQLite lab store: runs, results, incidents, the audit trail, approvals, quarantine and issues.

One file holds everything the API, the agent and the MCP servers share. WAL mode lets
the MCP server processes read while the API writes.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
  id TEXT PRIMARY KEY, kind TEXT NOT NULL, created_at REAL NOT NULL, label TEXT, status TEXT, meta TEXT
);
CREATE TABLE IF NOT EXISTS results (
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, device_id TEXT NOT NULL, build_id TEXT,
  test TEXT NOT NULL, status TEXT NOT NULL, message TEXT, tags TEXT, started_at REAL, duration_s REAL,
  seq INTEGER, truth TEXT
);
CREATE INDEX IF NOT EXISTS results_run ON results(run_id);
CREATE INDEX IF NOT EXISTS results_test ON results(test, build_id);
CREATE TABLE IF NOT EXISTS incidents (
  id TEXT PRIMARY KEY, run_id TEXT NOT NULL, created_at REAL, updated_at REAL, status TEXT, planner TEXT,
  cluster TEXT, verdict TEXT, grounding TEXT, summary TEXT, stats TEXT
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, incident_id TEXT, run_id TEXT, ts REAL, kind TEXT, payload TEXT
);
CREATE INDEX IF NOT EXISTS events_incident ON events(incident_id);
CREATE TABLE IF NOT EXISTS approvals (
  id TEXT PRIMARY KEY, incident_id TEXT, run_id TEXT, action TEXT, args TEXT, args_hash TEXT, tier INTEGER,
  rationale TEXT, evidence TEXT, status TEXT, requested_at REAL, decided_at REAL, decided_by TEXT,
  comment TEXT, consumed_at REAL
);
CREATE TABLE IF NOT EXISTS quarantine (
  test TEXT PRIMARY KEY, reason TEXT, incident_id TEXT, created_at REAL, active INTEGER
);
CREATE TABLE IF NOT EXISTS issues (
  id TEXT PRIMARY KEY, title TEXT, body TEXT, labels TEXT, severity TEXT, test TEXT, signature TEXT,
  incident_id TEXT, evidence TEXT, created_at REAL, status TEXT
);
CREATE TABLE IF NOT EXISTS device_state (
  device_id TEXT PRIMARY KEY, circuit TEXT, failed_recoveries INTEGER, locked_by TEXT, note TEXT, updated_at REAL
);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT);
"""


@dataclass
class TestResult:
    run_id: str
    device_id: str
    build_id: str
    test: str
    status: str  # PASS | FAIL | SKIP
    message: str = ""
    tags: list[str] = field(default_factory=list)
    started_at: float = 0.0
    duration_s: float = 0.0
    seq: int = 0
    truth: list[str] | None = None  # ground-truth causes, evaluation only; never shown to the agent


def args_hash(action: str, args: dict) -> str:
    canonical = json.dumps({"action": action, "args": args}, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()[:24]


def _j(value: Any) -> str | None:
    return None if value is None else json.dumps(value, default=str)


def _l(value: str | None) -> Any:
    return None if value is None else json.loads(value)


class LabStore:
    def __init__(self, path: str | Path = ":memory:"):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path, check_same_thread=False, timeout=30)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            if self.path != ":memory:":
                self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(SCHEMA)
            self._conn.commit()

    # ------------------------------------------------------------------ helpers
    def _exec(self, sql: str, params: tuple | list = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self._conn.execute(sql, params)
            self._conn.commit()
            return cur

    def _all(self, sql: str, params: tuple | list = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    def _one(self, sql: str, params: tuple | list = ()) -> dict | None:
        with self._lock:
            row = self._conn.execute(sql, params).fetchone()
            return dict(row) if row else None

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ------------------------------------------------------------------ kv
    def set_kv(self, key: str, value: Any) -> None:
        self._exec("INSERT INTO kv(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                   (key, json.dumps(value, default=str)))

    def get_kv(self, key: str, default: Any = None) -> Any:
        row = self._one("SELECT value FROM kv WHERE key=?", (key,))
        return json.loads(row["value"]) if row else default

    # ------------------------------------------------------------------ runs and results
    def create_run(self, kind: str, label: str = "", meta: dict | None = None, run_id: str | None = None) -> str:
        run_id = run_id or f"{kind}-{uuid.uuid4().hex[:8]}"
        self._exec("INSERT INTO runs(id, kind, created_at, label, status, meta) VALUES(?,?,?,?,?,?)",
                   (run_id, kind, time.time(), label, "running", _j(meta or {})))
        return run_id

    def finish_run(self, run_id: str, status: str = "done") -> None:
        self._exec("UPDATE runs SET status=? WHERE id=?", (status, run_id))

    def get_run(self, run_id: str) -> dict | None:
        row = self._one("SELECT * FROM runs WHERE id=?", (run_id,))
        if row:
            row["meta"] = _l(row["meta"])
        return row

    def runs(self, kind: str | None = None, limit: int = 50) -> list[dict]:
        sql, params = "SELECT * FROM runs", []
        if kind:
            sql += " WHERE kind=?"
            params.append(kind)
        rows = self._all(sql + " ORDER BY created_at DESC, rowid DESC LIMIT ?", [*params, limit])
        for r in rows:
            r["meta"] = _l(r["meta"])
        return rows

    def add_results(self, results: list[TestResult]) -> list[int]:
        ids = []
        with self._lock:
            for r in results:
                cur = self._conn.execute(
                    "INSERT INTO results(run_id, device_id, build_id, test, status, message, tags, started_at,"
                    " duration_s, seq, truth) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (r.run_id, r.device_id, r.build_id, r.test, r.status, r.message, _j(r.tags), r.started_at,
                     r.duration_s, r.seq, _j(r.truth)),
                )
                ids.append(cur.lastrowid)
            self._conn.commit()
        return ids

    def _rows(self, rows: list[dict], include_truth: bool) -> list[dict]:
        for r in rows:
            r["tags"] = _l(r["tags"]) or []
            if include_truth:
                r["truth"] = _l(r["truth"])
            else:
                r.pop("truth", None)
        return rows

    def results(self, run_id: str, test: str | None = None, device_id: str | None = None,
                include_truth: bool = False) -> list[dict]:
        sql, params = "SELECT * FROM results WHERE run_id=?", [run_id]
        if test:
            sql += " AND test=?"
            params.append(test)
        if device_id:
            sql += " AND device_id=?"
            params.append(device_id)
        return self._rows(self._all(sql + " ORDER BY device_id, seq", params), include_truth)

    def failures(self, run_id: str, include_quarantined: bool = False, include_truth: bool = False) -> list[dict]:
        rows = self._rows(self._all("SELECT * FROM results WHERE run_id=? AND status='FAIL' ORDER BY device_id, seq",
                                    (run_id,)), include_truth)
        if include_quarantined:
            return rows
        quarantined = self.quarantined_tests()
        return [r for r in rows if r["test"] not in quarantined]

    def history(self, test: str | None = None, build_id: str | None = None, device_id: str | None = None,
                kinds: tuple[str, ...] = ("nightly",), before_run: str | None = None, limit: int = 200) -> list[dict]:
        placeholders = ",".join("?" * len(kinds))
        sql = ("SELECT results.*, runs.kind AS run_kind, runs.created_at AS run_created FROM results "
               f"JOIN runs ON runs.id = results.run_id WHERE runs.kind IN ({placeholders})")
        params: list[Any] = list(kinds)
        if test:
            sql += " AND results.test=?"
            params.append(test)
        if build_id:
            sql += " AND results.build_id=?"
            params.append(build_id)
        if device_id:
            sql += " AND results.device_id=?"
            params.append(device_id)
        if before_run:
            run = self.get_run(before_run)
            if run:
                sql += " AND (runs.created_at < ? OR (runs.created_at = ? AND runs.rowid < (SELECT rowid FROM runs WHERE id=?)))"
                params += [run["created_at"], run["created_at"], before_run]
        sql += " ORDER BY runs.created_at DESC, runs.rowid DESC, results.id DESC LIMIT ?"
        params.append(limit)
        return self._rows(self._all(sql, params), include_truth=False)

    # ------------------------------------------------------------------ incidents and events
    def create_incident(self, run_id: str, cluster: dict, planner: str, incident_id: str | None = None) -> str:
        incident_id = incident_id or f"inc-{uuid.uuid4().hex[:8]}"
        now = time.time()
        self._exec("INSERT OR IGNORE INTO incidents(id, run_id, created_at, updated_at, status, planner, cluster, stats)"
                   " VALUES(?,?,?,?,?,?,?,?)",
                   (incident_id, run_id, now, now, "investigating", planner, _j(cluster), _j({})))
        return incident_id

    def update_incident(self, incident_id: str, **fields: Any) -> None:
        allowed = {"status", "planner", "verdict", "grounding", "summary", "stats", "cluster"}
        sets, params = [], []
        for k, v in fields.items():
            if k not in allowed:
                raise KeyError(k)
            sets.append(f"{k}=?")
            params.append(_j(v) if k in {"verdict", "grounding", "stats", "cluster"} else v)
        sets.append("updated_at=?")
        params += [time.time(), incident_id]
        self._exec(f"UPDATE incidents SET {', '.join(sets)} WHERE id=?", params)

    def _incident(self, row: dict | None) -> dict | None:
        if row:
            for k in ("cluster", "verdict", "grounding", "stats"):
                row[k] = _l(row[k])
        return row

    def get_incident(self, incident_id: str) -> dict | None:
        return self._incident(self._one("SELECT * FROM incidents WHERE id=?", (incident_id,)))

    def incidents(self, run_id: str | None = None, limit: int = 200) -> list[dict]:
        if run_id:
            rows = self._all("SELECT * FROM incidents WHERE run_id=? ORDER BY created_at, rowid", (run_id,))
        else:
            rows = self._all("SELECT * FROM incidents ORDER BY created_at DESC, rowid DESC LIMIT ?", (limit,))
        return [self._incident(r) for r in rows]

    def add_event(self, incident_id: str | None, kind: str, payload: dict, run_id: str | None = None) -> int:
        cur = self._exec("INSERT INTO events(incident_id, run_id, ts, kind, payload) VALUES(?,?,?,?,?)",
                         (incident_id, run_id, time.time(), kind, _j(payload)))
        return cur.lastrowid

    def events(self, incident_id: str | None = None, run_id: str | None = None, after_id: int = 0) -> list[dict]:
        sql, params = "SELECT * FROM events WHERE id > ?", [after_id]
        if incident_id:
            sql += " AND incident_id=?"
            params.append(incident_id)
        if run_id:
            sql += " AND run_id=?"
            params.append(run_id)
        rows = self._all(sql + " ORDER BY id", params)
        for r in rows:
            r["payload"] = _l(r["payload"])
        return rows

    # ------------------------------------------------------------------ approvals
    def ensure_approval(self, approval_id: str, *, incident_id: str, run_id: str, action: str, args: dict,
                        tier: int, rationale: str, evidence: list[str]) -> dict:
        """Idempotent: the graph node that requests approval re-runs when it resumes."""
        self._exec(
            "INSERT OR IGNORE INTO approvals(id, incident_id, run_id, action, args, args_hash, tier, rationale,"
            " evidence, status, requested_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (approval_id, incident_id, run_id, action, _j(args), args_hash(action, args), tier, rationale,
             _j(evidence), "pending", time.time()),
        )
        return self.get_approval(approval_id)

    def _approval(self, row: dict | None) -> dict | None:
        if row:
            row["args"] = _l(row["args"])
            row["evidence"] = _l(row["evidence"]) or []
        return row

    def get_approval(self, approval_id: str) -> dict | None:
        return self._approval(self._one("SELECT * FROM approvals WHERE id=?", (approval_id,)))

    def approvals(self, status: str | None = None, run_id: str | None = None) -> list[dict]:
        sql, params = "SELECT * FROM approvals WHERE 1=1", []
        if status:
            sql += " AND status=?"
            params.append(status)
        if run_id:
            sql += " AND run_id=?"
            params.append(run_id)
        return [self._approval(r) for r in self._all(sql + " ORDER BY requested_at, rowid", params)]

    def decide_approval(self, approval_id: str, approved: bool, by: str, comment: str = "") -> dict:
        row = self.get_approval(approval_id)
        if not row:
            raise KeyError(approval_id)
        if row["status"] != "pending":
            return row
        self._exec("UPDATE approvals SET status=?, decided_at=?, decided_by=?, comment=? WHERE id=? AND status='pending'",
                   ("approved" if approved else "rejected", time.time(), by, comment, approval_id))
        return self.get_approval(approval_id)

    def consume_approval(self, approval_id: str | None, action: str, args: dict) -> tuple[bool, str]:
        """Server-side check for tier-2/3 actions: a matching, approved, unused approval."""
        if not approval_id:
            return False, "this action requires an approval_id from a human approval"
        with self._lock:
            row = self.get_approval(approval_id)
            if not row:
                return False, f"unknown approval {approval_id}"
            if row["status"] != "approved":
                return False, f"approval {approval_id} is {row['status']}"
            if row["consumed_at"]:
                return False, f"approval {approval_id} was already used"
            if row["action"] != action or row["args_hash"] != args_hash(action, args):
                return False, f"approval {approval_id} was granted for a different action or arguments"
            self._conn.execute("UPDATE approvals SET consumed_at=? WHERE id=?", (time.time(), approval_id))
            self._conn.commit()
        return True, "ok"

    # ------------------------------------------------------------------ quarantine and issues
    def quarantine(self, test: str, reason: str, incident_id: str | None) -> None:
        self._exec("INSERT INTO quarantine(test, reason, incident_id, created_at, active) VALUES(?,?,?,?,1) "
                   "ON CONFLICT(test) DO UPDATE SET reason=excluded.reason, incident_id=excluded.incident_id,"
                   " created_at=excluded.created_at, active=1", (test, reason, incident_id, time.time()))

    def quarantined_tests(self) -> set[str]:
        return {r["test"] for r in self._all("SELECT test FROM quarantine WHERE active=1")}

    def quarantine_list(self) -> list[dict]:
        return self._all("SELECT * FROM quarantine WHERE active=1 ORDER BY created_at")

    def create_issue(self, *, title: str, body: str, labels: list[str], severity: str, test: str | None,
                     signature: str | None, incident_id: str | None, evidence: list[str]) -> dict:
        n = (self._one("SELECT COUNT(*) AS n FROM issues") or {"n": 0})["n"] + 1
        issue_id = f"LP-{n}"
        self._exec("INSERT INTO issues(id, title, body, labels, severity, test, signature, incident_id, evidence,"
                   " created_at, status) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                   (issue_id, title, body, _j(labels), severity, test, signature, incident_id, _j(evidence),
                    time.time(), "open"))
        return self.get_issue(issue_id)

    def get_issue(self, issue_id: str) -> dict | None:
        row = self._one("SELECT * FROM issues WHERE id=?", (issue_id,))
        if row:
            row["labels"] = _l(row["labels"]) or []
            row["evidence"] = _l(row["evidence"]) or []
        return row

    def issues(self, status: str | None = "open") -> list[dict]:
        sql, params = "SELECT id FROM issues", []
        if status:
            sql += " WHERE status=?"
            params.append(status)
        return [self.get_issue(r["id"]) for r in self._all(sql + " ORDER BY created_at, rowid", params)]

    # ------------------------------------------------------------------ device state (circuit breakers, locks)
    def device_state(self, device_id: str) -> dict:
        row = self._one("SELECT * FROM device_state WHERE device_id=?", (device_id,))
        return row or {"device_id": device_id, "circuit": "closed", "failed_recoveries": 0, "locked_by": None,
                       "note": None, "updated_at": None}

    def set_device_state(self, device_id: str, **fields: Any) -> dict:
        state = self.device_state(device_id)
        state.update(fields)
        state["updated_at"] = time.time()
        self._exec("INSERT INTO device_state(device_id, circuit, failed_recoveries, locked_by, note, updated_at)"
                   " VALUES(?,?,?,?,?,?) ON CONFLICT(device_id) DO UPDATE SET circuit=excluded.circuit,"
                   " failed_recoveries=excluded.failed_recoveries, locked_by=excluded.locked_by,"
                   " note=excluded.note, updated_at=excluded.updated_at",
                   (device_id, state["circuit"], state["failed_recoveries"], state["locked_by"], state["note"],
                    state["updated_at"]))
        return state

    def device_states(self) -> list[dict]:
        return self._all("SELECT * FROM device_state ORDER BY device_id")


def result_dict(r: TestResult) -> dict:
    return asdict(r)
