"""Run 事件总线：本地手柄事件与 Postgres 跨副本共享（phonectl/cluster/events.py）。

- `MemoryEventBus`：进程内（单机/测试）；
- `PostgresEventBus`：run_events 表（run_id, seq, ts, payload），publish 在事务内用
  pg_advisory_xact_lock(hashtext(run_id)) 串行分配 seq；subscribe 轮询增量读取，
  遇到 done/error 事件结束（与现有 SSE 行为一致）。
限制：首版轮询（默认 100ms，可配），未用 LISTEN/NOTIFY；run_events 未自动清理。
"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any, AsyncIterator

from phonectl.db import Database

SCHEMA = """
CREATE TABLE IF NOT EXISTS run_events (
  run_id TEXT NOT NULL,
  seq BIGINT NOT NULL,
  ts DOUBLE PRECISION NOT NULL,
  payload TEXT NOT NULL,
  PRIMARY KEY (run_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_run_events_run ON run_events(run_id, seq);
"""


def _is_terminal(ev: dict[str, Any]) -> bool:
    return str(ev.get("type") or "") in ("done", "error")


class MemoryEventBus:
    def __init__(self) -> None:
        self._events: dict[str, list[dict[str, Any]]] = {}
        self._lock = asyncio.Lock()

    def publish(self, run_id: str, event: dict[str, Any]) -> dict[str, Any]:
        self._events.setdefault(run_id, []).append(dict(event))
        return dict(event)

    async def subscribe(self, run_id: str, from_seq: int = 0, poll_interval: float = 0.1) -> AsyncIterator[dict[str, Any]]:
        idx = max(0, int(from_seq))
        while True:
            items = self._events.get(run_id, [])
            while idx < len(items):
                ev = items[idx]
                idx += 1
                yield dict(ev)
                if _is_terminal(ev):
                    return
            await asyncio.sleep(max(0.01, float(poll_interval)))

    def events(self, run_id: str) -> list[dict[str, Any]]:
        return list(self._events.get(run_id, []))


class PostgresEventBus:
    def __init__(self, db: Database, *, poll_interval: float = 0.1):
        if db.backend != "postgres":
            raise ValueError("PostgresEventBus 需要 postgres 后端 Database")
        self.db = db
        self.poll_interval = float(poll_interval)
        self.db.init_schema(SCHEMA)

    def publish(self, run_id: str, event: dict[str, Any]) -> dict[str, Any]:
        t = time.time()
        payload = json.dumps(event, ensure_ascii=False)
        with self.db.transaction() as c:
            c.execute("SELECT pg_advisory_xact_lock(hashtext(?))", (str(run_id),)).fetchone()
            row = c.execute("SELECT COALESCE(MAX(seq), 0) + 1 AS n FROM run_events WHERE run_id=?",
                            (str(run_id),)).fetchone()
            seq = int(row["n"])
            c.execute("INSERT INTO run_events (run_id, seq, ts, payload) VALUES (?,?,?,?)",
                      (str(run_id), seq, t, payload))
        return dict(event)

    async def subscribe(self, run_id: str, from_seq: int = 0,
                        poll_interval: float | None = None) -> AsyncIterator[dict[str, Any]]:
        last = int(from_seq)
        interval = self.poll_interval if poll_interval is None else max(0.01, float(poll_interval))
        while True:
            rows = await asyncio.to_thread(
                self.db.query,
                "SELECT seq, payload FROM run_events WHERE run_id=? AND seq>? ORDER BY seq ASC LIMIT 500",
                (str(run_id), last))
            for r in rows:
                last = int(r["seq"])
                try:
                    ev = json.loads(r["payload"])
                except Exception:  # noqa: BLE001
                    ev = {"type": "message", "raw": str(r["payload"])}
                yield ev
                if _is_terminal(ev):
                    return
            await asyncio.sleep(interval)

    def events(self, run_id: str) -> list[dict[str, Any]]:
        rows = self.db.query("SELECT payload FROM run_events WHERE run_id=? ORDER BY seq ASC", (str(run_id),))
        out = []
        for r in rows:
            try:
                out.append(json.loads(r["payload"]))
            except Exception:  # noqa: BLE001
                pass
        return out
