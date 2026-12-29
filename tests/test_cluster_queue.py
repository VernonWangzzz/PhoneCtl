"""tests/test_cluster_queue.py — 队列多副本：共享任务/绑定 + 各副本 worker 只领取本地在线 Agent 任务。"""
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

TOKEN = "cq-tok"


def H():
    return {"X-PhoneCtl-Token": TOKEN}


def _hello(agent_id="and-1", device_id="dev-1"):
    return {
        "type": "hello", "agent_id": agent_id, "name": "Android box", "version": "0.1.0",
        "devices": [{"id": device_id, "platform": "android", "name": "S931U", "width": 1080,
                     "height": 2340, "modes": ["accessibility"], "capabilities": ["node"]}],
        "capabilities": ["stream.h264"], "js_runtime": "rhino",
    }


def _app(monkeypatch, tmp: Path, replica_id: str, dev_id: str):
    monkeypatch.setenv("PHONECTL_DB_BACKEND", "postgres")
    monkeypatch.setenv("PHONECTL_REPLICA_ID", replica_id)
    monkeypatch.setenv("PHONECTL_REPLICA_HEARTBEAT", "5")
    cfg = Config(data_root=tmp / replica_id, templates_dir=tmp, profiles_dir=tmp, token=TOKEN)
    cfg.ensure_dirs()
    st = AppState(cfg, pool=DevicePool([FakeDriver(dev_id)]), chain=PerceiveChain([TreePerceiver()]))
    st.refresh_devices()
    return create_app(st, TOKEN)


def _wait(pred, timeout: float = 6.0, interval: float = 0.05):
    t0 = time.time()
    last = None
    while time.time() - t0 < timeout:
        last = pred()
        if last:
            return last
        time.sleep(interval)
    raise AssertionError(f"等待超时: {last!r}")


def test_queue_multi_replica_enqueue_other_and_reconnect_worker(postgres_dsn: str, tmp_path: Path, monkeypatch):
    with isolated_schema(postgres_dsn) as (_schema, dsn):
        monkeypatch.setenv("PHONECTL_POSTGRES_DSN", dsn)
        app_a = _app(monkeypatch, tmp_path, "rep-a", "local-a")
        app_b = _app(monkeypatch, tmp_path, "rep-b", "local-b")
        try:
            with TestClient(app_a) as ca, TestClient(app_b) as cb:
                # Agent 连在 A 上
                with ca.websocket_connect(f"/agent/v2/ws?token={TOKEN}") as ws:
                    ws.send_text(json.dumps(_hello("and-1", "dev-1")))
                    assert ws.receive_json()["type"] == "hello_ack"
                    # 绑定共享：B 能看到 device→agent 绑定
                    b_bind = _wait(lambda: cb.get("/queue/bindings", headers=H()).json()["bindings"])
                    assert b_bind[0]["device_id"] == "dev-1" and b_bind[0]["agent_id"] == "and-1"
                    # 在 B 入队（device_id 解析共享绑定到 and-1）
                    r = cb.post("/queue/tasks", headers=H(), json={
                        "method": "tap_text", "device_id": "dev-1", "params": {"target": "登录"},
                        "timeout_s": 5, "max_attempts": 2})
                    assert r.status_code == 200, r.text
                    task = r.json()["task"]
                    assert task["agent_id"] == "and-1" and task["status"] == "pending"
                    tid = task["id"]
                    # 只有 A 的 worker 领取（B worker 本地无在线 agent），A 的 ws 收到 call
                    call = ws.receive_json()
                    assert call["type"] == "call" and call["method"] == "tap_text"
                    assert call["params"] == {"target": "登录"}
                    ws.send_text(json.dumps({"type": "result", "id": call["id"], "ok": True,
                                             "data": {"tapped": True}}))
                    done = _wait(lambda: (lambda t: t if t["status"] == "done" else None)(
                        cb.get(f"/queue/tasks/{tid}", headers=H()).json()))
                    assert done["result"] == {"tapped": True} and done["attempts"] == 1
                    assert ca.get(f"/queue/tasks/{tid}", headers=H()).json()["status"] == "done"
                # Agent 从 A 断开
                _wait(lambda: ca.get("/agents", headers=H()).json()["agents"] == [])
                # 离线时经 A 入队（共享绑定仍解析到 and-1），任务保持 pending
                r2 = ca.post("/queue/tasks", headers=H(), json={
                    "method": "list_devices", "device_id": "dev-1", "params": {"k": 1},
                    "timeout_s": 5, "max_attempts": 2})
                tid2 = r2.json()["task"]["id"]
                time.sleep(0.25)
                assert cb.get(f"/queue/tasks/{tid2}", headers=H()).json()["status"] == "pending"
                # Agent 重连到 B → B 的 worker 领取并派发（跨副本恢复），A 不重复领取
                with cb.websocket_connect(f"/agent/v2/ws?token={TOKEN}") as ws_b:
                    ws_b.send_text(json.dumps(_hello("and-1", "dev-1")))
                    assert ws_b.receive_json()["type"] == "hello_ack"
                    call2 = ws_b.receive_json()
                    assert call2["type"] == "call" and call2["method"] == "list_devices"
                    assert call2["params"] == {"k": 1}
                    ws_b.send_text(json.dumps({"type": "result", "id": call2["id"], "ok": True,
                                               "data": {"devices": [{"id": "dev-1"}]}}))
                    done2 = _wait(lambda: (lambda t: t if t["status"] == "done" else None)(
                        ca.get(f"/queue/tasks/{tid2}", headers=H()).json()))
                    assert done2["result"] == {"devices": [{"id": "dev-1"}]}
                    assert done2["attempts"] == 1
        finally:
            for app in (app_a, app_b):
                for attr in ("task_queue", "subcontrols"):
                    obj = getattr(app.state, attr, None)
                    if obj is not None and hasattr(obj, "close"):
                        obj.close()
