"""tests/test_cluster_presence.py — PresenceStore（Memory 与真实 Postgres 16 同套行为）。"""
from __future__ import annotations

import pytest

from phonectl.cluster.presence import MemoryPresence, PostgresPresence, open_presence
from phonectl.db import open_db
from tests.pg_util import isolated_schema

DEV_A = [{"id": "devA", "platform": "android"}, {"id": "devB", "platform": "ios"}]
DEV_LOCAL = [{"id": "loc1", "platform": "android"}]


def _run_suite(p: object) -> None:
    # 副本注册/心跳/在线判定
    r = p.register_replica("rep-a", "http://a:8840", DEV_LOCAL, {"v": 1}, now=100.0)
    assert r["id"] == "rep-a" and r["devices"] == DEV_LOCAL
    p.replica_heartbeat("rep-b", "http://b:8840", [], now=100.0)
    reps = p.list_replicas(now=110.0, ttl=45.0)
    assert [x["id"] for x in reps] == ["rep-a", "rep-b"] and all(x["online"] for x in reps)
    p.replica_heartbeat("rep-a", "http://a2:8840", None, now=120.0)
    ra = [x for x in p.list_replicas(now=120.0, ttl=45.0) if x["id"] == "rep-a"][0]
    assert ra["url"] == "http://a2:8840" and ra["devices"] == DEV_LOCAL and ra["last_seen"] == 120.0
    late = p.list_replicas(now=170.0, ttl=45.0)
    assert all(x["online"] is False for x in late)
    # Agent 连接/归属/设备映射
    p.agent_connected("agent-1", "rep-a", DEV_A, now=100.0)
    a = p.agent_owner("agent-1", now=110.0, ttl=45.0)
    assert a["replica_id"] == "rep-a" and a["online"] is True and len(a["devices"]) == 2
    for did in ("devA", "devB"):
        d = p.device_owner(did, now=110.0, ttl=45.0)
        assert d["kind"] == "agent" and d["agent_id"] == "agent-1" and d["replica_id"] == "rep-a" and d["online"]
    assert p.online_agents_for_replica("rep-a", now=110.0, ttl=45.0) == {"agent-1"}
    assert p.online_agents_for_replica("rep-b", now=110.0, ttl=45.0) == set()
    # 本地设备登记：清理消失设备
    assert p.register_local_devices("rep-a", DEV_LOCAL, now=100.0) == 1
    d = p.device_owner("loc1", now=110.0, ttl=45.0)
    assert d["kind"] == "local" and d["replica_id"] == "rep-a" and d["online"]
    p.register_local_devices("rep-a", [], now=120.0)
    assert p.device_owner("loc1", now=120.0, ttl=45.0) is None
    # 心跳刷新 Agent 和设备时间；过期判定
    assert p.touch_agents("rep-a", now=130.0) == 1
    assert p.device_owner("devA", now=150.0, ttl=45.0)["online"] is True
    assert p.agent_owner("agent-1", now=200.0, ttl=45.0)["online"] is False
    # 旧连接断开不误删新副本归属
    p.agent_connected("agent-1", "rep-b", [DEV_A[0]], now=140.0)
    assert p.agent_disconnected("agent-1", "rep-a") is False
    assert p.agent_owner("agent-1", now=140.0)["replica_id"] == "rep-b"
    assert p.device_owner("devA", now=140.0)["replica_id"] == "rep-b"
    assert p.device_owner("devB", now=140.0) is None  # 换副本清掉旧设备
    assert p.agent_disconnected("agent-1", "rep-b") is True
    assert p.agent_owner("agent-1", now=140.0) is None and p.device_owner("devA", now=140.0) is None
    # Run 归属与过期
    p.register_run("run-1", "rep-a", "devA", ttl=60.0, now=100.0)
    assert p.run_owner("run-1", now=130.0)["online"] is True
    assert p.run_owner("run-1", now=200.0)["online"] is False
    # cleanup_expired
    p.agent_connected("agent-old", "rep-a", [{"id": "old-dev"}], now=1000.0)
    p.register_local_devices("rep-a", [{"id": "old-loc"}], now=1000.0)
    p.register_run("run-old", "rep-a", ttl=10.0, now=1000.0)
    cleaned = p.cleanup_expired(now=1200.0, ttl=45.0)
    assert cleaned["agents"] >= 1 and cleaned["devices"] >= 2 and cleaned["runs"] >= 1
    assert p.agent_owner("agent-old", now=1200.0) is None
    assert p.device_owner("old-loc", now=1200.0) is None
    assert p.run_owner("run-old", now=1200.0) is None
    # status 摘要
    st = p.status(now=1200.0, ttl=45.0)
    assert "replicas" in st and "agents" in st and "online_agents" in st and st["device_owners"] == 0
    # remove replica
    assert p.remove_replica("rep-b") is True and p.remove_replica("rep-b") is False


def test_memory_presence():
    _run_suite(MemoryPresence(ttl=45.0))


def test_postgres_presence(postgres_dsn: str):
    with isolated_schema(postgres_dsn) as (_schema, dsn):
        db = open_db("/tmp/u.db", dsn=dsn, backend="postgres")
        try:
            _run_suite(PostgresPresence(db, ttl=45.0))
            # 持久化验证：同 schema 新 Database 实例能看到副本/Agent
            db2 = open_db("/tmp/u2.db", dsn=dsn, backend="postgres")
            p2 = PostgresPresence(db2, ttl=45.0)
            p2.register_replica("rep-persist", "http://p:1", [], now=300.0)
            p2.agent_connected("ag-persist", "rep-persist", [{"id": "dp"}], now=300.0)
            db3 = open_db("/tmp/u3.db", dsn=dsn, backend="postgres")
            p3 = PostgresPresence(db3, ttl=45.0)
            assert p3.agent_owner("ag-persist", now=310.0)["replica_id"] == "rep-persist"
            assert p3.device_owner("dp", now=310.0)["kind"] == "agent"
            db2.close()
            db3.close()
        finally:
            db.close()


def test_open_presence_helper(postgres_dsn: str, monkeypatch):
    monkeypatch.delenv("PHONECTL_DB_BACKEND", raising=False)
    assert isinstance(open_presence(), MemoryPresence)
    with isolated_schema(postgres_dsn) as (_schema, dsn):
        p = open_presence("/tmp/u.db", dsn=dsn, backend="postgres")
        assert isinstance(p, PostgresPresence)
        p.register_replica("r", "http://x", [], now=1.0)
        assert p.list_replicas(now=2.0)[0]["id"] == "r"
        p.db.close()
