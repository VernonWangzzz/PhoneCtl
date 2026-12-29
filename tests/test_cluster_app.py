"""tests/test_cluster_app.py — 控制面多副本接线：replica/agent/device presence、409 归属守卫、/cluster/status。"""
from __future__ import annotations

import json
import time
from pathlib import Path

from fastapi.testclient import TestClient

from phonectl.config import Config
from phonectl.devices.pool import DevicePool
from phonectl.perceive.chain import PerceiveChain
from phonectl.perceive.tree import TreePerceiver
from phonectl.server.app import create_app
from phonectl.service import AppState
from tests.conftest import FakeDriver
from tests.pg_util import isolated_schema

TOKEN = "cl-tok"


def H():
    return {"X-PhoneCtl-Token": TOKEN}


def _app(monkeypatch, tmp: Path, replica_id: str, dev_id: str):
    monkeypatch.setenv("PHONECTL_DB_BACKEND", "postgres")
    monkeypatch.setenv("PHONECTL_REPLICA_ID", replica_id)
    monkeypatch.setenv("PHONECTL_REPLICA_URL", f"http://{replica_id}:8840")
    monkeypatch.setenv("PHONECTL_REPLICA_HEARTBEAT", "1")
    cfg = Config(data_root=tmp / replica_id, templates_dir=tmp, profiles_dir=tmp, token=TOKEN)
    cfg.ensure_dirs()
    st = AppState(cfg, pool=DevicePool([FakeDriver(dev_id)]), chain=PerceiveChain([TreePerceiver()]))
    st.refresh_devices()
    return create_app(st, TOKEN), st


def _hello(agent_id: str, dev_id: str):
    return {
        "type": "hello", "agent_id": agent_id, "name": "Agent box", "version": "0.1.0",
        "devices": [{"id": dev_id, "platform": "android", "name": "Remote Phone", "width": 1080,
                     "height": 2340, "modes": ["accessibility"], "capabilities": ["node"]}],
        "capabilities": ["stream.h264"], "js_runtime": "rhino",
    }


def _wait(pred, timeout: float = 15.0, interval: float = 0.05):
    t0 = time.time()
    last = None
    while time.time() - t0 < timeout:
        last = pred()
        if last:
            return last
        time.sleep(interval)
    raise AssertionError(f"等待超时: {last!r}")


def test_cluster_presence_guard_and_status_across_two_replicas(postgres_dsn: str, tmp_path: Path, monkeypatch):
    with isolated_schema(postgres_dsn) as (_schema, dsn):
        monkeypatch.setenv("PHONECTL_POSTGRES_DSN", dsn)
        app_a, _ = _app(monkeypatch, tmp_path, "rep-a", "dev-a")
        app_b, _ = _app(monkeypatch, tmp_path, "rep-b", "dev-b")
        with TestClient(app_a) as ca, TestClient(app_b) as cb:
            # 单机无法启用？确认启用 + 副本/本地设备已注册
            sa = ca.get("/cluster/status", headers=H()).json()
            assert sa["enabled"] is True and sa["replica_id"] == "rep-a" and sa["db_backend"] == "postgres"
            st = _wait(lambda: (lambda r: r if r.get("enabled") and len(r["replicas"]) == 2
                                and r["device_owners"] >= 2 else None)(
                cb.get("/cluster/status", headers=H()).json()))
            assert {r["id"] for r in st["replicas"]} == {"rep-a", "rep-b"}
            # 未认证/租户限制基线：无 token 401
            assert ca.get("/cluster/status").status_code == 401

            # 设备归属守卫：B 访问 A 的本地设备 → 409（带 owner 信息，不盲打）
            r = cb.get("/devices/dev-a/observe", headers=H())
            assert r.status_code == 409, r.text
            detail = r.json()["detail"]
            assert detail == {"code": "device_owned_by_other_replica", "device_id": "dev-a",
                              "owner_replica": "rep-a", "owner_url": "http://rep-a:8840"}
            # B 自己的本地设备正常
            own = cb.get("/devices/dev-b/observe", headers=H())
            assert own.status_code == 200 and "screen_text" in own.json()
            # A 的设备在 A 上正常
            assert ca.get("/devices/dev-a/observe", headers=H()).status_code == 200

            # Agent WS 连接 A → presence 记录 agent/devices，B 访问该设备 409；断开后归属清除
            with cb.websocket_connect(f"/agent/v2/ws?token={TOKEN}") as ws_b:
                ws_b.send_text(json.dumps(_hello("ag-b", "rem-b")))
                assert ws_b.receive_json()["type"] == "hello_ack"
                st2 = _wait(lambda: (lambda s: s if any(a["agent_id"] == "ag-b" for a in s["agents"]) else None)(
                    cb.get("/cluster/status", headers=H()).json()))
                assert any(a["agent_id"] == "ag-b" and a["replica_id"] == "rep-b" for a in st2["agents"])
                # A 访问 B 的 agent 设备 → 409 owner rep-b
                ar = ca.get("/devices/rem-b/observe", headers=H())
                assert ar.status_code == 409 and ar.json()["detail"]["owner_replica"] == "rep-b"
                # Agent 路径同样有归属守卫（/agents/{id}*）
                ag = ca.get("/agents/ag-b/events/stream", headers=H())
                assert ag.status_code == 409
                assert ag.json()["detail"]["code"] == "agent_owned_by_other_replica"
                assert ag.json()["detail"]["owner_replica"] == "rep-b"
                # B 自己访问 rem-b 不触发 409 归属错误（查询本地已知 Agent 信息，避免 observe 等待远端响应超时）
                br = cb.get("/agents/ag-b", headers=H())
                assert br.status_code == 200, br.text
                assert not (br.status_code == 409 and isinstance(br.json().get("detail"), dict))
            # WS 正常关闭 → finally 调 agent_disconnected（poll 直到清除）
            def _gone() -> bool:
                s = cb.get("/cluster/status", headers=H()).json()
                return all(a["agent_id"] != "ag-b" for a in s["agents"])
            _wait(_gone)
            # 归属清除后 A 不再 409（变成 404 未知设备/驱动）
            after = ca.get("/devices/rem-b/observe", headers=H())
            assert after.status_code == 404
            # 队列统计也在 status 中
            assert "queue" in ca.get("/cluster/status", headers=H()).json()

        # 关闭 DB 连接（lifespan 已关 presence；其余 store 手动关），避免 drop schema 被锁
        for app in (app_a, app_b):
            for attr in ("task_queue", "subcontrols"):
                obj = getattr(app.state, attr, None)
                if obj is not None and hasattr(obj, "close"):
                    obj.close()


def test_cluster_disabled_for_sqlite_default(tmp_path: Path):
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path, token=TOKEN)
    cfg.ensure_dirs()
    st = AppState(cfg, pool=DevicePool([FakeDriver("dev-s")]), chain=PerceiveChain([TreePerceiver()]))
    app = create_app(st, TOKEN)
    c = TestClient(app)
    r = c.get("/cluster/status", headers=H())
    assert r.status_code == 200 and r.json() == {"enabled": False, "replica_id": None, "db_backend": "sqlite"}
    # SQLite 单机下设备接口行为不变（不存在 409）
    assert c.get("/devices/dev-s/observe", headers=H()).status_code == 200
