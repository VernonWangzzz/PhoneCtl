"""共享录制存储（多副本录制状态/步骤落同一 Postgres；SQLite 单机仍用内存 Recorder）。

表 record_sessions(scope PRIMARY KEY, active, steps JSON, updated_at)
scope：master 或 tenant:<tid>。
限制：录制会话在副本宕机时不迁移；仅保证任意副本上的 start/status/tap/stop 语义一致。
"""
from __future__ import annotations

import json
import time
from typing import Any

from phonectl.db import Database
from phonectl.flows.recorder import make_step

SCHEMA = """
CREATE TABLE IF NOT EXISTS record_sessions (
  scope TEXT PRIMARY KEY,
  active INTEGER NOT NULL DEFAULT 0,
  steps TEXT NOT NULL DEFAULT '[]',
  updated_at DOUBLE PRECISION NOT NULL
)
"""


class SharedRecorderStore:
    def __init__(self, db: Database):
        self.db = db
        self.db.init_schema(SCHEMA)

    def session(self, scope: str) -> "SharedRecorder":
        return SharedRecorder(self, str(scope))


class SharedRecorder:
    def __init__(self, store: SharedRecorderStore, scope: str):
        self.store = store
        self.db = store.db
        self.scope = scope

    def start(self) -> None:
        now = time.time()
        self.db.execute(
            "INSERT INTO record_sessions (scope, active, steps, updated_at) VALUES (?, 1, '[]', ?) "
            "ON CONFLICT(scope) DO UPDATE SET active=1, steps='[]', updated_at=excluded.updated_at",
            (self.scope, now))

    def stop(self) -> None:
        self.db.execute("UPDATE record_sessions SET active=0, updated_at=? WHERE scope=?",
                        (time.time(), self.scope))

    @property
    def active(self) -> bool:
        try:
            row = self.db.query_one("SELECT active FROM record_sessions WHERE scope=?", (self.scope,))
        except Exception:  # noqa: BLE001
            return False
        return bool(row and int(row["active"] or 0))

    @property
    def steps(self) -> list[dict[str, Any]]:
        try:
            row = self.db.query_one("SELECT steps FROM record_sessions WHERE scope=?", (self.scope,))
        except Exception:  # noqa: BLE001
            return []
        if not row:
            return []
        try:
            data = json.loads(row["steps"] or "[]")
            return data if isinstance(data, list) else []
        except Exception:  # noqa: BLE001
            return []

    def record(self, kind: str, **kw: Any) -> bool:
        step = make_step(kind, **kw)  # 未知动作仍按原语义抛 ValueError
        sql = "SELECT active, steps FROM record_sessions WHERE scope=?" + (
            " FOR UPDATE" if self.db.backend == "postgres" else "")
        try:
            with self.db.transaction() as c:
                row = c.execute(sql, (self.scope,)).fetchone()
                if not row or not int(row["active"] or 0):
                    return False
                try:
                    steps = json.loads(row["steps"] or "[]")
                except Exception:  # noqa: BLE001
                    steps = []
                if not isinstance(steps, list):
                    steps = []
                steps.append(step)
                c.execute("UPDATE record_sessions SET steps=?, updated_at=? WHERE scope=?",
                          (json.dumps(steps, ensure_ascii=False), time.time(), self.scope))
            return True
        except Exception:  # noqa: BLE001 - 录制失败不阻塞设备动作
            return False

    def to_flow(self, name: str | None = None) -> dict[str, Any]:
        from datetime import datetime

        return {
            "name": name or f"recorded-{datetime.now().strftime('%Y%m%d')}",
            "description": "录制生成",
            "steps": list(self.steps),
        }
