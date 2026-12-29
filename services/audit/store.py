"""跨服务审计日志（M22，append-only；SQLite 默认 / PostgreSQL 可选，见 phonectl/db.py）。

记录控制面/云控/计费的写操作：时间、service、actor_type/actor_id、action、target、结果、detail(JSON)。
注意：不记录 token/api_key/密码等凭据；detail 由调用方自行脱敏。
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from phonectl.db import Database, open_db

SCHEMA = """
CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  service TEXT NOT NULL DEFAULT '',
  actor_type TEXT NOT NULL DEFAULT '',
  actor_id TEXT NOT NULL DEFAULT '',
  action TEXT NOT NULL DEFAULT '',
  target_type TEXT NOT NULL DEFAULT '',
  target_id TEXT NOT NULL DEFAULT '',
  result TEXT NOT NULL DEFAULT '',
  detail TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_log(ts);
CREATE INDEX IF NOT EXISTS idx_audit_service ON audit_log(service);
CREATE INDEX IF NOT EXISTS idx_audit_actor ON audit_log(actor_id);
CREATE TABLE IF NOT EXISTS audit_alert_state (
  rule TEXT PRIMARY KEY,
  last_fired_at REAL NOT NULL
);
"""


def _now(ts: float | None) -> float:
    return datetime.now(timezone.utc).timestamp() if ts is None else float(ts)


class AuditStore:
    def __init__(self, path: Path | str | Database):
        self._owns_db = not isinstance(path, Database)
        if isinstance(path, Database):
            self.db = path
            self.path = Path("postgres")
        else:
            self.path = Path(path)
            self.db = open_db(self.path, dsn=os.environ.get("PHONECTL_AUDIT_DSN") or None)
        self._lock = self.db.lock
        self._conn = self.db.conn
        self.db.init_schema(SCHEMA)

    def close(self) -> None:
        if self._owns_db:
            self.db.close()

    def record(self, *, service: str, actor_type: str, actor_id: str, action: str,
               target_type: str = "", target_id: str = "", result: str = "ok",
               detail: dict[str, Any] | None = None, ts: float | None = None) -> dict[str, Any]:
        t = _now(ts)
        raw = json.dumps(detail or {}, ensure_ascii=False)
        params = (t, service, actor_type, actor_id, action, target_type, target_id, result, raw)
        with self._lock:
            if self.db.backend == "postgres":
                row = self._conn.execute(
                    """INSERT INTO audit_log (ts, service, actor_type, actor_id, action, target_type, target_id, result, detail)
                       VALUES (?,?,?,?,?,?,?,?,?) RETURNING *""", params).fetchone()
                self._conn.commit()
            else:
                cur = self._conn.execute(
                    """INSERT INTO audit_log (ts, service, actor_type, actor_id, action, target_type, target_id, result, detail)
                       VALUES (?,?,?,?,?,?,?,?,?)""", params)
                self._conn.commit()
                row = self._conn.execute("SELECT * FROM audit_log WHERE id=?", (cur.lastrowid,)).fetchone()
        return self._row(row)

    @staticmethod
    def _row(row: Any) -> dict[str, Any]:
        d = dict(row)
        try:
            d["detail"] = json.loads(d.get("detail") or "{}")
        except Exception:  # noqa: BLE001
            d["detail"] = {}
        return d

    def query(self, *, service: str | None = None, actor_type: str | None = None,
              actor_id: str | None = None, action: str | None = None,
              target_id: str | None = None, result: str | None = None,
              since: float | None = None, until: float | None = None,
              limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
        q = "SELECT * FROM audit_log WHERE 1=1"
        params: list[Any] = []
        for col, val in (("service", service), ("actor_type", actor_type), ("actor_id", actor_id),
                         ("action", action), ("target_id", target_id), ("result", result)):
            if val is not None and val != "":
                q += f" AND {col}=?"
                params.append(val)
        if since is not None:
            q += " AND ts>=?"
            params.append(float(since))
        if until is not None:
            q += " AND ts<=?"
            params.append(float(until))
        q += " ORDER BY id DESC LIMIT ? OFFSET ?"
        params.append(max(1, min(int(limit), 1000)))
        params.append(max(0, int(offset)))
        with self._lock:
            rows = self._conn.execute(q, params).fetchall()
        return [self._row(r) for r in rows]

    def count(self, **filters: Any) -> int:
        q = "SELECT COUNT(*) AS n FROM audit_log WHERE 1=1"
        params: list[Any] = []
        for col in ("service", "actor_type", "actor_id", "action", "target_id", "result"):
            val = filters.get(col)
            if val is not None and val != "":
                q += f" AND {col}=?"
                params.append(val)
        if filters.get("since") is not None:
            q += " AND ts>=?"
            params.append(float(filters["since"]))
        if filters.get("until") is not None:
            q += " AND ts<=?"
            params.append(float(filters["until"]))
        with self._lock:
            return int(self._conn.execute(q, params).fetchone()["n"])

    # ---- 归档用：按 id 升序取 ts < cutoff 的事件并可按 id 删除 ----
    def select_for_archive(self, cutoff_ts: float, limit: int = 50000) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM audit_log WHERE ts < ? ORDER BY id ASC LIMIT ?",
                (float(cutoff_ts), max(1, min(int(limit), 200000)))).fetchall()
        return [self._row(r) for r in rows]

    def delete_ids(self, ids: list[int]) -> int:
        if not ids:
            return 0
        deleted = 0
        with self._lock:
            for i in range(0, len(ids), 500):
                chunk = [int(x) for x in ids[i:i + 500]]
                marks = ",".join("?" * len(chunk))
                cur = self._conn.execute(f"DELETE FROM audit_log WHERE id IN ({marks})", chunk)
                deleted += cur.rowcount
            self._conn.commit()
        return deleted

    # ---- 告警冷却状态 ----
    def get_alert_state(self, rule: str) -> float | None:
        with self._lock:
            row = self._conn.execute("SELECT last_fired_at FROM audit_alert_state WHERE rule=?", (rule,)).fetchone()
        return float(row["last_fired_at"]) if row else None

    def set_alert_state(self, rule: str, ts: float) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO audit_alert_state (rule, last_fired_at) VALUES (?, ?) "
                "ON CONFLICT(rule) DO UPDATE SET last_fired_at=excluded.last_fired_at", (rule, float(ts)))
            self._conn.commit()


def audit_from_env(service_name: str | None = None) -> AuditStore | None:
    """根据 env PHONECTL_AUDIT_DB 构建 AuditStore；未配置返回 None（不记录）。"""
    import os

    p = os.environ.get("PHONECTL_AUDIT_DB")
    if not p:
        return None
    return AuditStore(p)
