"""Ops state (SQLite): proposals, policies, executions, settings and the audit log.

The audit log is append-only and hash-chained: each entry stores the hash of the previous one,
so editing or deleting a past entry breaks verify_chain(). Every proposal, approval, rejection,
execution, policy change and kill-switch change is logged (Rule 2).
"""

import hashlib
import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS audit (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, wall_ts TEXT NOT NULL, sim_ts TEXT, actor TEXT NOT NULL,
  event TEXT NOT NULL, ref_id TEXT, detail TEXT NOT NULL, prev_hash TEXT NOT NULL, hash TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS proposals (
  id TEXT PRIMARY KEY, kind TEXT NOT NULL, action TEXT NOT NULL, tier TEXT NOT NULL, target TEXT,
  payload TEXT NOT NULL, rationale TEXT, source TEXT NOT NULL, origin_ref TEXT, run_ref TEXT,
  status TEXT NOT NULL, created_sim TEXT, created_wall TEXT, decided_by TEXT, decided_sim TEXT,
  decision_note TEXT, result TEXT);
CREATE TABLE IF NOT EXISTS policies (
  id TEXT PRIMARY KEY, proposal_id TEXT, action TEXT NOT NULL, spec TEXT NOT NULL, status TEXT NOT NULL,
  approved_by TEXT, created_sim TEXT, expires_sim TEXT, status_note TEXT);
CREATE TABLE IF NOT EXISTS executions (
  id INTEGER PRIMARY KEY AUTOINCREMENT, sim_action_id TEXT, proposal_id TEXT, policy_id TEXT,
  action TEXT NOT NULL, job_id TEXT, pro_id TEXT, params TEXT, cost_usd REAL, executed_sim TEXT,
  status TEXT NOT NULL, error TEXT);
CREATE TABLE IF NOT EXISTS experiments (
  id TEXT PRIMARY KEY, proposal_id TEXT, action TEXT NOT NULL, spec TEXT NOT NULL, spec_hash TEXT NOT NULL,
  status TEXT NOT NULL, approved_by TEXT, started_sim TEXT, enrol_end_sim TEXT, readout_due_sim TEXT,
  status_note TEXT, readout TEXT, decision TEXT, decided_by TEXT, decided_sim TEXT, decision_note TEXT);
CREATE TABLE IF NOT EXISTS assignments (
  id INTEGER PRIMARY KEY AUTOINCREMENT, experiment_id TEXT NOT NULL, unit_id TEXT NOT NULL, arm TEXT NOT NULL,
  enrolled_sim TEXT NOT NULL, exec_status TEXT, sim_action_id TEXT, cost_usd REAL, detail TEXT,
  UNIQUE (experiment_id, unit_id));
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""
GENESIS = "0" * 64


def _wall() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class OpsDB:
    def __init__(self, path: str = ":memory:"):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            self.conn.executescript(SCHEMA)
        self._seq = {"PRP": 0, "POL": 0, "EXP": 0}
        for prefix, table in (("PRP", "proposals"), ("POL", "policies"), ("EXP", "experiments")):
            row = self.conn.execute(f"SELECT id FROM {table} ORDER BY id DESC LIMIT 1").fetchone()
            self._seq[prefix] = int(row["id"].split("-")[1]) if row else 0

    def new_id(self, prefix: str) -> str:
        with self.lock:
            self._seq[prefix] += 1
            return f"{prefix}-{self._seq[prefix]:05d}"

    # ---------------------------------------------------------------- audit
    def audit(self, actor: str, event: str, ref_id: Optional[str], detail: Dict[str, Any],
              sim_ts: Optional[str] = None) -> int:
        with self.lock:
            prev = self.conn.execute("SELECT hash FROM audit ORDER BY seq DESC LIMIT 1").fetchone()
            prev_hash = prev["hash"] if prev else GENESIS
            wall = _wall()
            d = json.dumps(detail, sort_keys=True, default=str)
            h = hashlib.sha256("|".join([prev_hash, wall, sim_ts or "", actor, event, ref_id or "", d]).encode()).hexdigest()
            cur = self.conn.execute(
                "INSERT INTO audit (wall_ts, sim_ts, actor, event, ref_id, detail, prev_hash, hash) VALUES (?,?,?,?,?,?,?,?)",
                (wall, sim_ts, actor, event, ref_id, d, prev_hash, h))
            return cur.lastrowid

    def audit_log(self, limit: int = 200, ref_id: Optional[str] = None) -> List[dict]:
        q, args = "SELECT * FROM audit", []
        if ref_id:
            q, args = q + " WHERE ref_id = ? OR detail LIKE ?", [ref_id, f"%{ref_id}%"]
        rows = self.conn.execute(q + " ORDER BY seq DESC LIMIT ?", args + [limit]).fetchall()
        return [{**dict(r), "detail": json.loads(r["detail"])} for r in rows]

    def verify_chain(self) -> Dict[str, Any]:
        prev = GENESIS
        n = 0
        for r in self.conn.execute("SELECT * FROM audit ORDER BY seq"):
            h = hashlib.sha256("|".join([prev, r["wall_ts"], r["sim_ts"] or "", r["actor"], r["event"],
                                         r["ref_id"] or "", r["detail"]]).encode()).hexdigest()
            if r["prev_hash"] != prev or r["hash"] != h:
                return {"ok": False, "entries": n, "broken_at": r["seq"]}
            prev, n = r["hash"], n + 1
        return {"ok": True, "entries": n}

    # ---------------------------------------------------------------- settings
    def setting(self, key: str, default: Any = None) -> Any:
        r = self.conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return json.loads(r["value"]) if r else default

    def set_setting(self, key: str, value: Any):
        with self.lock:
            self.conn.execute("INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                              (key, json.dumps(value)))

    # ---------------------------------------------------------------- rows
    @staticmethod
    def _row(r, json_cols=("payload", "rationale", "result", "spec", "params", "readout", "detail")) -> Optional[dict]:
        if r is None:
            return None
        d = dict(r)
        for c in json_cols:
            if c in d and d[c] is not None:
                d[c] = json.loads(d[c])
        return d

    def insert(self, table: str, row: Dict[str, Any]):
        row = {k: (json.dumps(v, default=str) if isinstance(v, (dict, list)) else v) for k, v in row.items()}
        with self.lock:
            cols = ", ".join(row)
            self.conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({', '.join('?' * len(row))})", list(row.values()))

    def update(self, table: str, id_: Any, **fields):
        fields = {k: (json.dumps(v, default=str) if isinstance(v, (dict, list)) else v) for k, v in fields.items()}
        with self.lock:
            self.conn.execute(f"UPDATE {table} SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?",
                              list(fields.values()) + [id_])

    def get(self, table: str, id_: Any) -> Optional[dict]:
        return self._row(self.conn.execute(f"SELECT * FROM {table} WHERE id = ?", (id_,)).fetchone())

    def select(self, table: str, where: str = "1=1", args=(), order: str = "id DESC", limit: int = 500) -> List[dict]:
        rows = self.conn.execute(f"SELECT * FROM {table} WHERE {where} ORDER BY {order} LIMIT ?", list(args) + [limit])
        return [self._row(r) for r in rows.fetchall()]
