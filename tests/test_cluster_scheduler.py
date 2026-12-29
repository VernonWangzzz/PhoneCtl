"""tests/test_cluster_scheduler.py — 多副本调度器 leader（真实 Redis）+ 共享 ScheduleStore（真实 Postgres）。"""
from __future__ import annotations

from pathlib import Path

from phonectl.coord import LeaderLock, RedisClient
from phonectl.db import open_db
from phonectl.scheduler.leader import SchedulerSupervisor
from phonectl.scheduler.store import ScheduleStore
from tests.pg_util import isolated_schema


class _FakeSvc:
    def __init__(self):
        self.started = 0
        self.shutdowns = 0

    def start(self):
        self.started += 1

    def shutdown(self):
        self.shutdowns += 1


def test_scheduler_leader_with_real_redis_and_pg_schedule_store(redis_url: str, postgres_dsn: str):
    from phonectl.config import Config

    client = RedisClient.from_url(redis_url)
    import uuid

    key = f"test:sched:leader:{uuid.uuid4().hex[:8]}"
    lock1 = LeaderLock(client, key, ttl_ms=1500, member="node-1")
    lock2 = LeaderLock(client, key, ttl_ms=1500, member="node-2")
    with isolated_schema(postgres_dsn) as (_schema, dsn):
        db1 = open_db("/tmp/s1.db", dsn=dsn, backend="postgres")
        db2 = open_db("/tmp/s2.db", dsn=dsn, backend="postgres")
        try:
            # 共享 ScheduleStore（两副本各自 Database 指同一 schema）
            st1 = ScheduleStore(db1)
            st2 = ScheduleStore(db2)
            st1.upsert({"name": "job-a", "flow": "demo", "cron": "*/5 * * * *"})
            assert st2.get("job-a")["flow"] == "demo"
            st2.upsert({"name": "job-a", "flow": "demo2", "interval": 30})
            assert st1.get("job-a")["flow"] == "demo2" and st1.get("job-a")["interval"] == 30
            # 两副本 supervisor 竞争 leader：仅一个 promoted，另一个 follower
            cfg1 = Config(data_root=Path("/tmp"), templates_dir=Path("/tmp"), profiles_dir=Path("/tmp"))
            svc1: list[_FakeSvc] = []
            svc2: list[_FakeSvc] = []

            def f1():
                s = _FakeSvc(); svc1.append(s); return s

            def f2():
                s = _FakeSvc(); svc2.append(s); return s

            s1 = SchedulerSupervisor(cfg1, lock=lock1, svc_factory=f1)
            s2 = SchedulerSupervisor(cfg1, lock=lock2, svc_factory=f2)
            assert s1.tick() == "promoted" and s2.tick() == "follower"
            assert len(svc1) == 1 and len(svc2) == 0
            # leader 优雅退出（释放锁）→ 另一副本立即接管
            s1.shutdown()
            assert s2.tick() == "promoted" and len(svc2) == 1 and svc2[0].started == 1
            s2.shutdown()
            assert client.get(key) is None
        finally:
            db1.close()
            db2.close()
