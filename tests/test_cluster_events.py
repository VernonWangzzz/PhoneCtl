"""tests/test_cluster_events.py — RunEventBus（Memory/PG）与跨副本 /runs/{id}/events SSE。"""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

from fastapi.testclient import TestClient

from phonectl.cluster.events import MemoryEventBus, PostgresEventBus
from phonectl.config import Config
from phonectl.db import open_db
from phonectl.devices.pool import DevicePool
from phonectl.perceive.chain import PerceiveChain
from phonectl.perceive.tree import TreePerceiver
from phonectl.server.app import create_app
from phonectl.service import AppState
from tests.conftest import FakeDriver
from tests.pg_util import isolated_schema

TOKEN = "ev-tok"


def H():
    return {"X-PhoneCtl-Token": TOKEN}


async def _collect(bus, run_id: str, from_seq: int = 0, max_events: int = 10):
    out = []
    async for ev in bus.subscribe(run_id, from_seq=from_seq, poll_interval=0.02):
        out.append(ev)
        if len(out) >= max_events:
            break
    return out


def test_memory_event_bus_publish_subscribe():
    bus = MemoryEventBus()
    bus.publish("r1", {"type": "start", "run_id": "r1"})
    bus.publish("r1", {"type": "step", "index": 1})
    bus.publish("r1", {"type": "done", "ok": True})
    bus.publish("r2", {"type": "start", "run_id": "r2"})
    evs = asyncio.run(_collect(bus, "r1"))
    assert [e["type"] for e in evs] == ["start", "step", "done"]
    evs2 = asyncio.run(_collect(bus, "r1", from_seq=1))
    assert [e["type"] for e in evs2] == ["step", "done"]
    assert len(bus.events("r1")) == 3 and bus.events("r2")[0]["type"] == "start"


def test_postgres_event_bus_publish_subscribe_and_isolation(postgres_dsn: str):
    with isolated_schema(postgres_dsn) as (_schema, dsn):
        db = open_db("/tmp/ev.db", dsn=dsn, backend="postgres")
        try:
            bus = PostgresEventBus(db, poll_interval=0.02)
            bus.publish("r1", {"type": "start", "run_id": "r1"})
            bus.publish("r1", {"type": "step", "index": 1, "detail": "中文"})
            bus.publish("r1", {"type": "done", "ok": True})
            bus.publish("r2", {"type": "start", "run_id": "r2"})
            evs = asyncio.run(_collect(bus, "r1"))
            assert [e["type"] for e in evs] == ["start", "step", "done"]
            assert evs[1]["detail"] == "中文"
            assert [e["type"] for e in asyncio.run(_collect(bus, "r1", from_seq=1))] == ["step", "done"]
            # 新 Database 实例/新 bus 也能读到同一 run 的事件（跨副本共享）
            db2 = open_db("/tmp/ev2.db", dsn=dsn, backend="postgres")
            bus2 = PostgresEventBus(db2)
            assert [e["type"] for e in bus2.events("r1")] == ["start", "step", "done"]
            db2.close()
        finally:
            db.close()


def _app(monkeypatch, tmp: Path, replica_id: str, dev_id: str):
    monkeypatch.setenv("PHONECTL_DB_BACKEND", "postgres")
    monkeypatch.setenv("PHONECTL_REPLICA_ID", replica_id)
    monkeypatch.setenv("PHONECTL_REPLICA_URL", f"http://{replica_id}:8840")
    monkeypatch.setenv("PHONECTL_REPLICA_HEARTBEAT", "5")
    cfg = Config(data_root=tmp / replica_id, templates_dir=tmp, profiles_dir=tmp, token=TOKEN)
    cfg.ensure_dirs()
    # 主控流程文件
    (cfg.profiles_dir / "flows.json").write_text(json.dumps({
        "_说明": "test", "demo": {"description": "events demo", "steps": ["log hello", "sleep 0.05"]}
    }, ensure_ascii=False), encoding="utf-8")
    st = AppState(cfg, pool=DevicePool([FakeDriver(dev_id)]), chain=PerceiveChain([TreePerceiver()]))
    st.refresh_devices()
    return create_app(st, TOKEN), st


def test_cross_replica_run_events_sse(postgres_dsn: str, tmp_path: Path, monkeypatch):
    with isolated_schema(postgres_dsn) as (_schema, dsn):
        monkeypatch.setenv("PHONECTL_POSTGRES_DSN", dsn)
        app_a, _ = _app(monkeypatch, tmp_path, "rep-a", "dev-a")
        app_b, _ = _app(monkeypatch, tmp_path, "rep-b", "dev-b")
        try:
            with TestClient(app_a) as ca, TestClient(app_b) as cb:
                # 集群模式 flows 在共享 ConfigStore：先保存再运行
                rs = ca.post("/flows/save", headers=H(), json={
                    "name": "demo", "flow": {"description": "events demo", "steps": ["log hello", "sleep 0.05"]}})
                assert rs.status_code == 200, rs.text
                # 在 A 上跑流程
                r = ca.post("/flows/demo/run", headers=H(), json={"device_id": "dev-a"})
                assert r.status_code == 200, r.text
                run_id = r.json()["run_id"]
                # 等 run 完成
                deadline = time.time() + 5
                while time.time() < deadline:
                    snap = ca.get(f"/runs/{run_id}", headers=H()).json()
                    if snap["state"] != "running":
                        break
                    time.sleep(0.05)
                assert snap["state"] == "done"
                # B 没有本地 handle，但能通过共享事件总线接收完整 SSE（start/step/done）
                events: list[dict] = []
                with cb.stream("GET", f"/runs/{run_id}/events", headers=H()) as resp:
                    assert resp.status_code == 200
                    for line in resp.iter_lines():
                        if line.startswith("data: "):
                            events.append(json.loads(line[6:]))
                            if events[-1].get("type") == "done":
                                break
                assert events and events[0]["type"] == "start" and events[-1]["type"] == "done"
                assert any(e.get("type") == "step" for e in events)
                assert events[0]["run_id"] == run_id
                # 未知 run 在 B 上 404
                assert cb.get("/runs/nope/events", headers=H()).status_code == 404
                # A 本地 SSE 原有路径仍可用
                local_events: list[dict] = []
                with ca.stream("GET", f"/runs/{run_id}/events", headers=H()) as resp2:
                    assert resp2.status_code == 200
                    for line in resp2.iter_lines():
                        if line.startswith("data: "):
                            local_events.append(json.loads(line[6:]))
                            if local_events[-1].get("type") == "done":
                                break
                assert [e["type"] for e in local_events][0] == "start"
                assert local_events[-1]["type"] == "done"
        finally:
            for app in (app_a, app_b):
                for attr in ("task_queue", "subcontrols"):
                    obj = getattr(app.state, attr, None)
                    if obj is not None and hasattr(obj, "close"):
                        obj.close()
