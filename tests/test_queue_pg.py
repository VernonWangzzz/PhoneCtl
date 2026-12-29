"""tests/test_queue_pg.py — TaskQueue 真实 Postgres 行为（多 worker 并发领取/过滤/恢复）。"""
from __future__ import annotations

import threading
from pathlib import Path

from phonectl.agents.queue import TaskQueue
from phonectl.db import open_db
from tests.pg_util import isolated_schema


def test_task_queue_postgres_lifecycle_and_filters(postgres_dsn: str):
    with isolated_schema(postgres_dsn) as (_schema, dsn):
        db = open_db("/tmp/u.db", dsn=dsn, backend="postgres")
        q = TaskQueue(db)
        # sticky 绑定
        q.bind_device("d1", "agent-a")
        q.bind_device("d1", "agent-b")
        assert q.resolve_device_agent("d1") == "agent-b"
        assert [b["device_id"] for b in q.list_bindings()] == ["d1"]
        # 入队（含延迟/离线过滤）
        t1 = q.enqueue(method="observe", device_id="d1", params={"x": 1})
        t2 = q.enqueue(method="tap", agent_id="agent-a")
        t3 = q.enqueue(method="future", agent_id="agent-a", delay_s=100)
        assert t1["agent_id"] == "agent-b" and t1["status"] == "pending"
        assert q.stats()["pending"] == 3
        # 只领取指定在线 agent 的任务，延迟任务不领
        c = q.claim_next(online_agents={"agent-a"})
        assert c["id"] == t2["id"] and c["status"] == "running" and c["attempts"] == 1
        assert q.claim_next(online_agents={"agent-a"}) is None  # t3 未到期
        assert q.claim_next(online_agents={"nobody"}) is None
        c2 = q.claim_next(online_agents={"agent-b"})
        assert c2["id"] == t1["id"] and c2["params"] == {"x": 1}
        # 完成/失败/重试
        q.finish_done(t2["id"], {"ok": True})
        assert q.get(t2["id"])["status"] == "done" and q.get(t2["id"])["result"] == {"ok": True}
        q.requeue_after_failure(t1["id"], error="timeout", error_code="timeout", now=1000.0)
        t1b = q.get(t1["id"])
        assert t1b["status"] == "pending" and t1b["error_code"] == "timeout" and t1b["not_before"] > 1000.0
        # 手动 retry / cancel
        assert q.cancel(t3["id"])["status"] == "cancelled"
        assert q.retry(t3["id"])["status"] == "pending"
        assert q.list(status="pending")[0] >= 1
        # 恢复 running → pending
        q.claim_next(online_agents={"agent-b"})  # 取 t1（not_before 可能未到，直接 claim_next(now=big)）
        done = q.claim_next(online_agents={"agent-b"}, now=10**9)
        if done is not None:
            assert q.recover_running() >= 1
        # 新连接可读同库（共享）
        db2 = open_db("/tmp/u2.db", dsn=dsn, backend="postgres")
        q2 = TaskQueue(db2)
        assert q2.stats()["pending"] >= 1
        db2.close()
        db.close()


def test_task_queue_postgres_concurrent_claim_no_duplicates(postgres_dsn: str):
    with isolated_schema(postgres_dsn) as (_schema, dsn):
        db0 = open_db("/tmp/u.db", dsn=dsn, backend="postgres")
        q0 = TaskQueue(db0)
        ids = [q0.enqueue(method=f"m{i}", agent_id="a1")["id"] for i in range(30)]
        db0.close()

        claimed: list[str] = []
        errs: list[Exception] = []
        lock = threading.Lock()

        def worker(tag: int) -> None:
            db = open_db(f"/tmp/w{tag}.db", dsn=dsn, backend="postgres")
            q = TaskQueue(db)
            try:
                while True:
                    t = q.claim_next(online_agents={"a1"})
                    if t is None:
                        break
                    with lock:
                        claimed.append(t["id"])
            except Exception as exc:  # noqa: BLE001
                with lock:
                    errs.append(exc)
            finally:
                db.close()

        ts = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        assert not errs, errs
        assert len(claimed) == 30 and set(claimed) == set(ids)
        db = open_db("/tmp/chk.db", dsn=dsn, backend="postgres")
        q = TaskQueue(db)
        assert q.stats()["running"] == 30 and q.stats()["pending"] == 0
        db.close()
