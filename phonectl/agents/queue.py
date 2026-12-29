"""持久化 Agent 任务队列（断点续跑）+ 设备→Agent sticky 绑定。

背景：Agent 出站 WSS 断开时，控制面原先把 pending RPC 直接标错；重启后也不留痕。
本模块提供 SQLite 持久队列：任务按 agent_id（或通过 sticky 设备绑定解析）入队，控制面后台 worker
在 Agent 在线时顺序派发；离线/超时自动退避重试（max_attempts），进程重启后 `recover_running()`
把中断的 running 任务回到 pending 并继续，Agent 重连时通过 wake 事件立即恢复派发（断点续跑）。

限制（如实）：
- 单机 SQLite，多副本共享同一 DB 文件不安全；同一任务串行派发（worker 单协程）。
- 业务错误（Agent 返回 ok=false）不重试，直接 failed；仅离线/超时/未预期异常重试。
- 不保证 at-most-once：请求已发出但超时，重试可能导致 Agent 端重复执行副作用（默认 max_attempts=3，可设 1）。
"""
from __future__ import annotations

import asyncio
import json
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from phonectl.db import Database, open_db

from phonectl.agents.registry import AgentCallError, AgentOfflineError, AgentRegistry, AgentTimeoutError

SCHEMA = """
CREATE TABLE IF NOT EXISTS queue_tasks (
  id TEXT PRIMARY KEY,
  agent_id TEXT NOT NULL,
  device_id TEXT NOT NULL DEFAULT '',
  method TEXT NOT NULL,
  params TEXT NOT NULL DEFAULT '{}',
  timeout_s REAL NOT NULL DEFAULT 30,
  max_attempts INTEGER NOT NULL DEFAULT 3,
  attempts INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'pending',
  not_before REAL NOT NULL DEFAULT 0,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  started_at REAL,
  finished_at REAL,
  result TEXT,
  error TEXT NOT NULL DEFAULT '',
  error_code TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_queue_status ON queue_tasks(status, not_before, created_at);
CREATE INDEX IF NOT EXISTS idx_queue_agent ON queue_tasks(agent_id);
CREATE TABLE IF NOT EXISTS agent_bindings (
  device_id TEXT PRIMARY KEY,
  agent_id TEXT NOT NULL,
  last_seen REAL NOT NULL,
  updated_at REAL NOT NULL
);
"""

STATUSES = ("pending", "running", "done", "failed", "cancelled")


class QueueError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def _now(ts: float | None = None) -> float:
    return time.time() if ts is None else float(ts)


class TaskQueue:
    """Agent 任务持久队列 + sticky 设备绑定（线程安全）。"""

    def __init__(self, path: "str | Path | Database"):
        self._owns_db = not isinstance(path, Database)
        if isinstance(path, Database):
            self.db = path
            self.path = Path("postgres")
        else:
            self.path = Path(path)
            self.db = open_db(self.path, dsn=os.environ.get("PHONECTL_AGENT_QUEUE_DSN") or None)
        self._lock = self.db.lock
        self._conn = self.db.conn
        self.db.init_schema(SCHEMA)

    def close(self) -> None:
        if self._owns_db:
            self.db.close()

    @staticmethod
    def _row(row: Any) -> dict[str, Any] | None:
        if row is None:
            return None
        d = dict(row)
        for k, default in (("params", {}), ("result", None)):
            raw = d.get(k)
            if raw is None:
                d[k] = default
                continue
            try:
                d[k] = json.loads(raw)
            except Exception:  # noqa: BLE001
                d[k] = default
        d["attempts"] = int(d.get("attempts") or 0)
        d["max_attempts"] = int(d.get("max_attempts") or 1)
        return d

    # ---- sticky 设备绑定 ----
    def bind_device(self, device_id: str, agent_id: str, ts: float | None = None) -> None:
        now = _now(ts)
        with self._lock:
            self._conn.execute(
                "INSERT INTO agent_bindings (device_id, agent_id, last_seen, updated_at) VALUES (?,?,?,?) "
                "ON CONFLICT(device_id) DO UPDATE SET agent_id=excluded.agent_id, last_seen=excluded.last_seen, "
                "updated_at=excluded.updated_at", (str(device_id), str(agent_id), now, now))
            self._conn.commit()

    def resolve_device_agent(self, device_id: str) -> str | None:
        with self._lock:
            row = self._conn.execute("SELECT agent_id FROM agent_bindings WHERE device_id=?", (device_id,)).fetchone()
            self._conn.commit()  # postgres: 结束只读事务，避免 idle in transaction 持锁
        return str(row["agent_id"]) if row else None

    def list_bindings(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM agent_bindings ORDER BY device_id").fetchall()
            self._conn.commit()
        return [dict(r) for r in rows]

    # ---- 任务 CRUD ----
    def enqueue(self, *, method: str, agent_id: str | None = None, device_id: str | None = None,
                params: dict[str, Any] | None = None, timeout_s: float = 30.0,
                max_attempts: int = 3, delay_s: float = 0.0,
                now: float | None = None) -> dict[str, Any]:
        method = str(method or "").strip()
        if not method:
            raise QueueError("bad_method", "method 不能为空")
        timeout_s = float(timeout_s)
        if not (0.5 <= timeout_s <= 600):
            raise QueueError("bad_timeout", "timeout_s 需在 0.5..600")
        max_attempts = int(max_attempts)
        if not (1 <= max_attempts <= 10):
            raise QueueError("bad_max_attempts", "max_attempts 需在 1..10")
        delay_s = max(0.0, float(delay_s))
        agent = (agent_id or "").strip()
        dev = (device_id or "").strip()
        if not agent:
            if not dev:
                raise QueueError("agent_unresolved", "需要 agent_id 或 device_id")
            resolved = self.resolve_device_agent(dev)
            if not resolved:
                raise QueueError("agent_unresolved", f"设备 {dev} 还没有 sticky Agent 绑定（等 Agent 首次上线或直接传 agent_id）")
            agent = resolved
        elif dev:
            # 同时给定时保持绑定一致（sticky 路由）
            self.bind_device(dev, agent, ts=now)
        tid = uuid.uuid4().hex[:16]
        t = _now(now)
        with self._lock:
            self._conn.execute(
                "INSERT INTO queue_tasks (id, agent_id, device_id, method, params, timeout_s, max_attempts, attempts,"
                " status, not_before, created_at, updated_at) VALUES (?,?,?,?,?,?,?,0,'pending',?,?,?)",
                (tid, agent, dev, method, json.dumps(params or {}, ensure_ascii=False), timeout_s,
                 max_attempts, t + delay_s, t, t))
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM queue_tasks WHERE id=?", (tid,)).fetchone()
        return self._row(row) or {}

    def get(self, task_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM queue_tasks WHERE id=?", (task_id,)).fetchone()
            self._conn.commit()
        return self._row(row)

    def list(self, *, status: str | None = None, agent_id: str | None = None,
             limit: int = 100, offset: int = 0) -> tuple[int, list[dict[str, Any]]]:
        q = "SELECT * FROM queue_tasks WHERE 1=1"
        params: list[Any] = []
        if status:
            q += " AND status=?"
            params.append(status)
        if agent_id:
            q += " AND agent_id=?"
            params.append(agent_id)
        qc = q.replace("SELECT *", "SELECT COUNT(*) AS n", 1)
        with self._lock:
            total = int(self._conn.execute(qc, params).fetchone()["n"])
            rows = self._conn.execute(
                q + " ORDER BY created_at ASC, id ASC LIMIT ? OFFSET ?",
                params + [max(1, min(int(limit), 500)), max(0, int(offset))]).fetchall()
            self._conn.commit()
        return total, [r for r in (self._row(x) for x in rows) if r]

    def stats(self) -> dict[str, int]:
        out = {s: 0 for s in STATUSES}
        with self._lock:
            for r in self._conn.execute("SELECT status, COUNT(*) AS n FROM queue_tasks GROUP BY status").fetchall():
                out[str(r["status"])] = int(r["n"])
            self._conn.commit()
        return out

    def cancel(self, task_id: str) -> dict[str, Any]:
        t = _now()
        with self._lock:
            row = self._conn.execute("SELECT status FROM queue_tasks WHERE id=?", (task_id,)).fetchone()
            if row is None:
                raise QueueError("not_found", f"任务不存在: {task_id}")
            st = str(row["status"])
            if st != "pending":
                raise QueueError("bad_state", f"只能取消 pending 任务（当前 {st}）")
            self._conn.execute("UPDATE queue_tasks SET status='cancelled', finished_at=?, updated_at=? WHERE id=?",
                               (t, t, task_id))
            self._conn.commit()
            out = self._row(self._conn.execute("SELECT * FROM queue_tasks WHERE id=?", (task_id,)).fetchone())
        return out or {}

    def retry(self, task_id: str, *, reset_attempts: bool = True) -> dict[str, Any]:
        t = _now()
        with self._lock:
            row = self._conn.execute("SELECT status FROM queue_tasks WHERE id=?", (task_id,)).fetchone()
            if row is None:
                raise QueueError("not_found", f"任务不存在: {task_id}")
            st = str(row["status"])
            if st not in ("failed", "cancelled"):
                raise QueueError("bad_state", f"只能重试 failed/cancelled 任务（当前 {st}）")
            self._conn.execute(
                "UPDATE queue_tasks SET status='pending', not_before=?, error='', error_code='',"
                " result=NULL, started_at=NULL, finished_at=NULL, updated_at=?"
                + (", attempts=0" if reset_attempts else "") + " WHERE id=?",
                (t, t, task_id))
            self._conn.commit()
            out = self._row(self._conn.execute("SELECT * FROM queue_tasks WHERE id=?", (task_id,)).fetchone())
        return out or {}

    def claim_next(self, *, online_agents: set[str] | None = None,
                   now: float | None = None) -> dict[str, Any] | None:
        """领取一个到期的 pending 任务（置 running、attempts+1）；无可领取返回 None。

        PostgreSQL：`FOR UPDATE SKIP LOCKED` 多 worker 并发领取不重复；SQLite：`BEGIN IMMEDIATE` 事务原子领取。
        """
        t = _now(now)
        if self.db.backend == "postgres":
            if online_agents is not None and not online_agents:
                return None
            with self._lock:
                try:
                    if online_agents is None:
                        row = self._conn.execute(
                            "UPDATE queue_tasks SET status='running', attempts=attempts+1, started_at=?, updated_at=? "
                            "WHERE id = (SELECT id FROM queue_tasks WHERE status='pending' AND not_before<=? "
                            "ORDER BY created_at ASC, id ASC FOR UPDATE SKIP LOCKED LIMIT 1) RETURNING *",
                            (t, t, t)).fetchone()
                    else:
                        row = self._conn.execute(
                            "UPDATE queue_tasks SET status='running', attempts=attempts+1, started_at=?, updated_at=? "
                            "WHERE id = (SELECT id FROM queue_tasks WHERE status='pending' AND not_before<=? "
                            "AND agent_id = ANY(?) ORDER BY created_at ASC, id ASC "
                            "FOR UPDATE SKIP LOCKED LIMIT 1) RETURNING *",
                            (t, t, t, sorted(online_agents))).fetchone()
                    self._conn.commit()
                except Exception:
                    self._conn.rollback()
                    raise
            return self._row(row)
        with self._lock:
            try:
                self._conn.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError:
                # 已有未结束事务（旧连接状态）：先回滚再开
                try:
                    self._conn.rollback()
                except Exception:  # noqa: BLE001
                    pass
                self._conn.execute("BEGIN IMMEDIATE")
            try:
                if online_agents is None:
                    row = self._conn.execute(
                        "SELECT id FROM queue_tasks WHERE status='pending' AND not_before<=? "
                        "ORDER BY created_at ASC, id ASC LIMIT 1", (t,)).fetchone()
                else:
                    if not online_agents:
                        self._conn.commit()
                        return None
                    marks = ",".join("?" * len(online_agents))
                    row = self._conn.execute(
                        f"SELECT id FROM queue_tasks WHERE status='pending' AND not_before<=? "
                        f"AND agent_id IN ({marks}) ORDER BY created_at ASC, id ASC LIMIT 1",
                        [t, *sorted(online_agents)]).fetchone()
                if row is None:
                    self._conn.commit()
                    return None
                tid = str(row["id"])
                self._conn.execute(
                    "UPDATE queue_tasks SET status='running', attempts=attempts+1, started_at=?, updated_at=? WHERE id=?",
                    (t, t, tid))
                self._conn.commit()
                out = self._row(self._conn.execute("SELECT * FROM queue_tasks WHERE id=?", (tid,)).fetchone())
            except Exception:
                try:
                    self._conn.rollback()
                except Exception:  # noqa: BLE001
                    pass
                raise
        return out

    def finish_done(self, task_id: str, result: Any) -> None:
        t = _now()
        with self._lock:
            self._conn.execute(
                "UPDATE queue_tasks SET status='done', result=?, error='', error_code='', finished_at=?, updated_at=? "
                "WHERE id=?", (json.dumps(result, ensure_ascii=False, default=str), t, t, task_id))
            self._conn.commit()

    def finish_failed(self, task_id: str, *, error: str, error_code: str = "") -> None:
        t = _now()
        with self._lock:
            self._conn.execute(
                "UPDATE queue_tasks SET status='failed', error=?, error_code=?, finished_at=?, updated_at=? WHERE id=?",
                (str(error)[:1000], str(error_code), t, t, task_id))
            self._conn.commit()

    def requeue_after_failure(self, task_id: str, *, error: str, error_code: str = "",
                              backoff_base: float = 1.0, backoff_max: float = 30.0,
                              now: float | None = None) -> str:
        """attempts >= max_attempts → failed；否则回到 pending 并按指数退避设置 not_before。返回新状态。"""
        t = _now(now)
        with self._lock:
            row = self._conn.execute("SELECT attempts, max_attempts FROM queue_tasks WHERE id=?", (task_id,)).fetchone()
            if row is None:
                raise QueueError("not_found", f"任务不存在: {task_id}")
            attempts = int(row["attempts"])
            max_attempts = int(row["max_attempts"])
            if attempts >= max_attempts:
                self._conn.execute(
                    "UPDATE queue_tasks SET status='failed', error=?, error_code=?, finished_at=?, updated_at=? WHERE id=?",
                    (str(error)[:1000], str(error_code), t, t, task_id))
                self._conn.commit()
                return "failed"
            delay = min(backoff_max, backoff_base * (2 ** max(0, attempts - 1)))
            self._conn.execute(
                "UPDATE queue_tasks SET status='pending', error=?, error_code=?, not_before=?, updated_at=? WHERE id=?",
                (str(error)[:1000], str(error_code), t + delay, t, task_id))
            self._conn.commit()
            return "pending"

    def recover_running(self) -> int:
        """进程重启：把上次中断的 running 任务回到 pending（立即到期，稍后重试；attempts 保留）。"""
        t = _now()
        with self._lock:
            cur = self._conn.execute(
                "UPDATE queue_tasks SET status='pending', not_before=?, updated_at=?, "
                "error='interrupted_by_restart', error_code='interrupted' WHERE status='running'", (t, t))
            self._conn.commit()
            return int(cur.rowcount or 0)


async def process_queue_once(queue: TaskQueue, registry: AgentRegistry, *, now: float | None = None,
                             max_tasks: int = 20, backoff_base: float = 1.0) -> list[dict[str, Any]]:
    """派发一轮：仅处理在线 Agent 的任务；成功→done，业务错误→failed，离线/超时→退避重试或 failed。"""
    processed: list[dict[str, Any]] = []
    for _ in range(max(1, int(max_tasks))):
        online = {a["agent_id"] for a in registry.list_agents()}
        task = queue.claim_next(online_agents=online, now=now)
        if task is None:
            break
        tid = str(task["id"])
        try:
            result = await registry.call(str(task["agent_id"]), str(task["method"]),
                                         dict(task.get("params") or {}), timeout=float(task["timeout_s"]))
            queue.finish_done(tid, result)
            processed.append({"id": tid, "status": "done"})
        except AgentCallError as exc:
            queue.finish_failed(tid, error=exc.message or exc.code, error_code=exc.code)
            processed.append({"id": tid, "status": "failed", "error_code": exc.code})
        except (AgentOfflineError, AgentTimeoutError) as exc:
            code = "offline" if isinstance(exc, AgentOfflineError) else "timeout"
            new_status = queue.requeue_after_failure(tid, error=str(exc), error_code=code,
                                                     backoff_base=backoff_base, now=now)
            processed.append({"id": tid, "status": new_status, "error_code": code})
        except Exception as exc:  # noqa: BLE001
            new_status = queue.requeue_after_failure(tid, error=f"{type(exc).__name__}: {exc}",
                                                     error_code="internal", backoff_base=backoff_base, now=now)
            processed.append({"id": tid, "status": new_status, "error_code": "internal"})
    return processed


class QueueWorker:
    """控制面后台 worker：wake 或定时轮询 process_queue_once；需在应用事件循环内 start/stop。"""

    def __init__(self, queue: TaskQueue, registry: AgentRegistry, *, interval: float = 0.5):
        self.queue = queue
        self.registry = registry
        self.interval = max(0.05, float(interval))
        self._wake: asyncio.Event | None = None
        self._task: asyncio.Task | None = None
        self._stop: asyncio.Event | None = None

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._wake = asyncio.Event()
        self._stop = asyncio.Event()
        self._task = asyncio.create_task(self._run())

    def wake(self) -> None:
        if self._wake is not None:
            self._wake.set()

    async def stop(self) -> None:
        if self._stop is not None:
            self._stop.set()
        if self._wake is not None:
            self._wake.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._task = None

    async def _run(self) -> None:
        assert self._wake is not None and self._stop is not None
        while not self._stop.is_set():
            try:
                await process_queue_once(self.queue, self.registry)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - worker 永不因单轮异常退出
                pass
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=self.interval)
            except asyncio.TimeoutError:
                pass
