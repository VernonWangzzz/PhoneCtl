"""定时任务持久化（schedules 表；SQLite 默认 / PostgreSQL 可选，见 phonectl/db.py）。"""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from phonectl.db import Database, open_db

SCHEMA = """
CREATE TABLE IF NOT EXISTS schedules (
  name TEXT PRIMARY KEY,
  flow TEXT NOT NULL,
  flows TEXT,
  device_id TEXT,
  cron TEXT,
  interval REAL,
  vars TEXT NOT NULL DEFAULT '{}',
  enabled INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL,
  last_run_at TEXT,
  last_run_id TEXT,
  last_ok INTEGER,
  last_error TEXT,
  kind TEXT NOT NULL DEFAULT 'flow',
  payload TEXT NOT NULL DEFAULT '{}'
)
"""

_MIGRATIONS = [
    ("kind", "ALTER TABLE schedules ADD COLUMN kind TEXT NOT NULL DEFAULT 'flow'"),
    ("payload", "ALTER TABLE schedules ADD COLUMN payload TEXT NOT NULL DEFAULT '{}'"),
]


class ScheduleStore:
    def __init__(self, path: Path | str | Database):
        self._owns_db = not isinstance(path, Database)
        if isinstance(path, Database):
            self.db = path
            self.path = Path("postgres")
        else:
            self.path = Path(path)
            self.db = open_db(self.path, dsn=os.environ.get("PHONECTL_SCHEDULES_DSN") or None)
        self._lock = self.db.lock
        self._conn = self.db.conn
        self.db.init_schema(SCHEMA)
        with self._lock:
            cols = self.db.table_columns("schedules")
            for col, ddl in _MIGRATIONS:
                if col not in cols:
                    self._conn.execute(ddl)
            self._conn.commit()

    def upsert(self, rec: dict[str, Any]) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        kind = str(rec.get("kind") or "flow")
        payload = rec.get("payload") or {}
        with self._lock:
            self._conn.execute(
                """INSERT INTO schedules (name, flow, flows, device_id, cron, interval, vars, kind, payload, enabled, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                   ON CONFLICT(name) DO UPDATE SET
                     flow=excluded.flow, flows=excluded.flows, device_id=excluded.device_id,
                     cron=excluded.cron, interval=excluded.interval, vars=excluded.vars,
                     kind=excluded.kind, payload=excluded.payload, enabled=1""",
                (rec["name"], rec.get("flow") or "", rec.get("flows"), rec.get("device_id"),
                 rec.get("cron"), rec.get("interval"),
                 json.dumps(rec.get("vars") or {}, ensure_ascii=False),
                 kind, json.dumps(payload, ensure_ascii=False), now),
            )
            self._conn.commit()

    def get(self, name: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM schedules WHERE name=?", (name,)).fetchone()
        return self._to_dict(row) if row else None

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM schedules ORDER BY name").fetchall()
        return [self._to_dict(r) for r in rows]

    def delete(self, name: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM schedules WHERE name=?", (name,))
            self._conn.commit()
            return cur.rowcount > 0

    def record_run(self, name: str, *, run_id: str | None, ok: bool, error: str | None = None) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE schedules SET last_run_at=?, last_run_id=?, last_ok=?, last_error=? WHERE name=?",
                (datetime.now().isoformat(timespec="seconds"), run_id, int(ok), error, name),
            )
            self._conn.commit()

    @staticmethod
    def _to_dict(row: Any) -> dict[str, Any]:
        d = dict(row)
        try:
            d["vars"] = json.loads(d.get("vars") or "{}")
        except Exception:  # noqa: BLE001
            d["vars"] = {}
        try:
            d["payload"] = json.loads(d.get("payload") or "{}")
        except Exception:  # noqa: BLE001
            d["payload"] = {}
        if not isinstance(d.get("payload"), dict):
            d["payload"] = {}
        d["kind"] = d.get("kind") or "flow"
        d["enabled"] = bool(d.get("enabled"))
        return d

    def close(self) -> None:
        if self._owns_db:
            self.db.close()
