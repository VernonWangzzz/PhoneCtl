from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from phonectl.config import Config
from phonectl.devices.pool import DevicePool
from phonectl.perceive.chain import PerceiveChain
from phonectl.perceive.tree import TreePerceiver
from phonectl.server.app import create_app
from phonectl.service import AppState
from tests.conftest import FakeDriver

TOKEN = "test-token"


def H():
    return {"X-PhoneCtl-Token": TOKEN}


@pytest.fixture
def env(tmp_path):
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path)
    cfg.ensure_dirs()
    st = AppState(cfg, pool=DevicePool([FakeDriver()]), chain=PerceiveChain([TreePerceiver()]))
    st.refresh_devices()
    app = create_app(st, TOKEN)
    return {"client": TestClient(app), "state": st, "app": app}


def hello_msg(agent_id="and-1", device_id="dev-1"):
    return {
        "type": "hello",
        "agent_id": agent_id,
        "name": "Android box",
        "version": "0.1.0",
        "devices": [{
            "id": device_id,
            "platform": "android",
            "name": "SM S931U",
            "width": 1080,
            "height": 2340,
            "modes": ["accessibility"],
            "capabilities": ["node", "stream"],
        }],
        "capabilities": ["stream.h264"],
        "js_runtime": "rhino",
    }


def test_agents_endpoints_require_token(env):
    c = env["client"]
    assert c.get("/agents").status_code == 401
    assert c.get("/agents", headers=H()).json() == {"agents": []}
    assert c.get("/agents/nope", headers=H()).status_code == 404
    assert c.post("/agents/nope/call", headers=H(), json={"method": "device.info"}).status_code == 404


def test_agent_ws_handshake_list_ping_event_and_disconnect(env):
    c, app = env["client"], env["app"]
    with c.websocket_connect(f"/agent/v2/ws?token={TOKEN}") as ws:
        ws.send_text(json.dumps(hello_msg()))
        ack = ws.receive_json()
        assert ack == {"type": "hello_ack", "agent_id": "and-1", "heartbeat_s": 15}

        res = c.get("/agents", headers=H())
        assert res.status_code == 200
        agents = res.json()["agents"]
        assert len(agents) == 1
        a = agents[0]
        assert a["agent_id"] == "and-1" and a["online"] is True
        assert a["devices"][0]["id"] == "dev-1"
        assert a["devices"][0]["platform"] == "android"
        assert a["js_runtime"] == "rhino"
        assert c.get("/agents/and-1", headers=H()).json()["name"] == "Android box"
        # AgentDriver 已挂进 DevicePool：设备列表同时出现本地设备与 Agent 设备
        devs = c.get("/devices", headers=H()).json()
        agent_dev = [d for d in devs if d["id"] == "dev-1"]
        assert agent_dev and agent_dev[0]["platform"] == "android"
        assert agent_dev[0]["meta"]["remote"] is True

        ws.send_text(json.dumps({"type": "ping"}))
        assert ws.receive_json() == {"type": "pong"}
        ws.send_text(json.dumps({"type": "event", "event": "log", "device_id": "dev-1",
                                 "payload": {"line": "hello agent"}}))
        # 事件落注册表（给一帧时间由服务端处理）
        for _ in range(20):
            if app.state.agents.events("and-1"):
                break
            import time
            time.sleep(0.02)
        evs = app.state.agents.events("and-1")
        assert evs and evs[-1]["event"] == "log" and evs[-1]["payload"]["line"] == "hello agent"
        # 非法消息 → error 回包但连接存活
        ws.send_text("{not-json")
        err = ws.receive_json()
        assert err["type"] == "error" and err["error"]["code"] == "bad_request"
        ws.send_text(json.dumps({"type": "ping"}))
        assert ws.receive_json() == {"type": "pong"}

    # 断开后注册表自动清理
    for _ in range(20):
        if c.get("/agents", headers=H()).json()["agents"] == []:
            break
        import time
        time.sleep(0.02)
    assert c.get("/agents", headers=H()).json()["agents"] == []


def test_agent_ws_rejects_bad_token(env):
    c = env["client"]
    with pytest.raises(WebSocketDisconnect):
        with c.websocket_connect("/agent/v2/ws?token=bad") as ws:
            ws.receive_json()


def test_agent_ws_requires_hello_first(env):
    c = env["client"]
    with c.websocket_connect(f"/agent/v2/ws?token={TOKEN}") as ws:
        ws.send_text(json.dumps({"type": "ping"}))
        err = ws.receive_json()
        assert err["type"] == "error"
        assert "首包必须是 hello" in err["error"]["message"]


def test_agent_event_endpoint_debug(env):
    c = env["client"]
    assert c.post("/agents/nope/event", headers=H(), json={"event": "x"}).status_code == 404
    with c.websocket_connect(f"/agent/v2/ws?token={TOKEN}") as ws:
        ws.send_text(json.dumps(hello_msg()))
        assert ws.receive_json()["type"] == "hello_ack"
        r = c.post("/agents/and-1/event", headers=H(),
                   json={"event": "progress", "payload": {"step": 2}})
        assert r.status_code == 200
        assert env["app"].state.agents.events("and-1")[-1]["payload"]["step"] == 2


def test_agent_ws_binary_jpeg_frame_reaches_device_stream(env):
    from phonectl.agent_protocol import BinaryFrame, FrameKind, pack_frame

    c, app = env["client"], env["app"]
    jpg = b"\xff\xd8GATEWAY\xff\xd9"
    with c.websocket_connect(f"/agent/v2/ws?token={TOKEN}") as ws:
        ws.send_text(json.dumps(hello_msg()))
        assert ws.receive_json()["type"] == "hello_ack"
        ws.send_bytes(pack_frame(BinaryFrame(kind=int(FrameKind.JPEG), payload=jpg, width=540, height=1170)))
        for _ in range(20):
            if app.state.agents.stream_frame("dev-1") == jpg:
                break
            import time
            time.sleep(0.02)
        assert app.state.agents.stream_frame("dev-1") == jpg
        # 非法二进制帧回 error 但连接仍可继续 ping/pong
        ws.send_bytes(b"\x00\x01")
        err = ws.receive_json()
        assert err["type"] == "error"
        ws.send_text(json.dumps({"type": "ping"}))
        assert ws.receive_json() == {"type": "pong"}


def test_agent_events_endpoint_lists_and_filters(env):
    c = env["client"]
    with c.websocket_connect(f"/agent/v2/ws?token={TOKEN}") as ws:
        ws.send_text(json.dumps(hello_msg()))
        assert ws.receive_json()["type"] == "hello_ack"
        ws.send_text(json.dumps({"type": "event", "event": "log", "device_id": "dev-1",
                                 "payload": {"line": "hello", "script_id": "s1"}}))
        ws.send_text(json.dumps({"type": "event", "event": "script.exit", "device_id": "dev-1",
                                 "payload": {"script_id": "s1", "status": "finished"}}))
        ws.send_text(json.dumps({"type": "ping"}))
        assert ws.receive_json() == {"type": "pong"}
        res = c.get("/agents/and-1/events", headers=H())
        assert res.status_code == 200
        events = res.json()["events"]
        assert {e["event"] for e in events} == {"log", "script.exit"}
        logs = c.get("/agents/and-1/events?event=log&limit=5", headers=H()).json()["events"]
        assert len(logs) == 1 and logs[0]["payload"]["line"] == "hello"
        assert c.get("/agents/nope/events", headers=H()).status_code == 404


def test_agent_scripts_run_endpoint_loads_starts_and_collects_events(env):
    from phonectl.agent_protocol import Hello
    c, app = env["client"], env["app"]
    reg = app.state.agents
    calls = []
    statuses = [{"running": True, "state": "running"},
                {"running": False, "state": "finished", "result": 7, "error": None, "duration_ms": 12}]

    async def fake_call(agent_id, method, params=None, timeout=30.0):
        if agent_id == "nope":
            raise KeyError("未知 agent")
        calls.append((agent_id, method, params or {}))
        if method == "script.load":
            return {"ok": True, "script_id": params["script_id"]}
        if method == "script.start":
            return {"ok": True, "script_id": params["script_id"], "state": "running"}
        if method == "script.status":
            return statuses.pop(0) if len(statuses) > 1 else statuses[0]
        raise AssertionError(method)

    reg.call = fake_call  # type: ignore[method-assign]
    reg.register(Hello.model_validate(hello_msg()), lambda msg: None)
    sid = "s-run-test"
    reg.events("and-1")  # 确保可读
    with reg._lock:
        reg._agents["and-1"].events.extend([
            {"ts": "2099-01-01T00:00:00", "event": "log", "device_id": "dev-1",
             "payload": {"line": "hello-run", "script_id": sid}},
            {"ts": "2099-01-01T00:00:00", "event": "log", "device_id": "dev-1",
             "payload": {"line": "other-script", "script_id": "other"}},
        ])
    res = c.post("/agents/and-1/scripts/run", headers=H(),
                 json={"script_id": sid, "source": "params.a + 2", "params": {"a": 5}, "wait_s": 2})
    assert res.status_code == 200
    data = res.json()
    assert data["state"] == "finished" and data["result"] == 7
    assert data["logs"] == ["hello-run"]
    methods = [m for _, m, _ in calls]
    assert methods[:3] == ["script.load", "script.start", "script.status"]
    assert calls[0][2]["params"] == {"a": 5}
    # 缺 source 与 script_id → 400；未知 agent → 404
    assert c.post("/agents/and-1/scripts/run", headers=H(), json={}).status_code == 400
    assert c.post("/agents/nope/scripts/run", headers=H(), json={"source": "1"}).status_code == 404
    assert c.get("/agents/nope/scripts", headers=H()).status_code == 404


def test_agent_reverse_call_to_server_handler(env):
    c, app = env["client"], env["app"]
    reg = app.state.agents
    seen = []

    async def fake_handler(agent_id, method, params):
        seen.append((agent_id, method, params))
        if method == "echo":
            return {"echo": params.get("x")}
        raise ValueError(f"未知控制面方法: {method}")

    reg.set_server_handler(fake_handler)
    with c.websocket_connect(f"/agent/v2/ws?token={TOKEN}") as ws:
        ws.send_text(json.dumps(hello_msg()))
        assert ws.receive_json()["type"] == "hello_ack"
        ws.send_text(json.dumps({"type": "call", "id": "rev-1", "method": "echo",
                                 "params": {"x": 42}, "timeout_ms": 5000}))
        res = ws.receive_json()
        assert res["type"] == "result" and res["id"] == "rev-1" and res["ok"] is True
        assert res["data"] == {"echo": 42}
        ws.send_text(json.dumps({"type": "call", "id": "rev-2", "method": "nope", "params": {}}))
        err = ws.receive_json()
        assert err["id"] == "rev-2" and err["ok"] is False
        assert err["error"]["code"] == "bad_request"
        assert "未知控制面方法" in err["error"]["message"]
        ws.send_text(json.dumps({"type": "ping"}))
        assert ws.receive_json() == {"type": "pong"}
    assert seen == [("and-1", "echo", {"x": 42}), ("and-1", "nope", {})]


def test_agent_event_ids_are_monotonic(env):
    c = env["client"]
    with c.websocket_connect(f"/agent/v2/ws?token={TOKEN}") as ws:
        ws.send_text(json.dumps(hello_msg()))
        assert ws.receive_json()["type"] == "hello_ack"
        for i in range(2):
            ws.send_text(json.dumps({"type": "event", "event": "log", "payload": {"line": f"l{i}"}}))
        ws.send_text(json.dumps({"type": "ping"}))
        assert ws.receive_json() == {"type": "pong"}
        evs = c.get("/agents/and-1/events", headers=H()).json()["events"]
        ids = [e["id"] for e in evs]
        assert len(ids) == 2 and ids[1] > ids[0]


def test_agent_scripts_run_encrypt_sends_pce1_ciphertext(env):
    from phonectl.script_crypto import decrypt_source, is_encrypted
    c, app = env["client"], env["app"]
    reg = app.state.agents
    env["state"].cfg.script_key = "sec-endpoint"
    calls = []

    async def fake_call(agent_id, method, params=None, timeout=30.0):
        calls.append((method, params or {}))
        if method == "script.load":
            return {"ok": True, "script_id": params["script_id"]}
        if method == "script.start":
            return {"ok": True, "script_id": params["script_id"], "state": "running"}
        if method == "script.status":
            return {"running": False, "state": "finished", "result": 3, "duration_ms": 5}
        return {}

    reg.call = fake_call  # type: ignore[method-assign]
    reg.register(__import__("phonectl.agent_protocol", fromlist=["Hello"]).Hello.model_validate(hello_msg()), lambda m: None)
    res = c.post("/agents/and-1/scripts/run", headers=H(),
                 json={"source": "params.a + 1", "params": {"a": 2}, "encrypt": True, "wait_s": 1})
    assert res.status_code == 200 and res.json()["result"] == 3
    load_params = calls[0][1]
    assert is_encrypted(load_params["source"])
    assert decrypt_source(load_params["source"], "sec-endpoint") == "params.a + 1"
    # 没有配置密钥时 encrypt 请求返回 400
    env["state"].cfg.script_key = ""
    r2 = c.post("/agents/and-1/scripts/run", headers=H(), json={"source": "1", "encrypt": True})
    assert r2.status_code == 400 and "密钥" in r2.text


def test_group_scripts_run_and_stop_fanout(env):
    c, app = env["client"], env["app"]
    reg = app.state.agents
    calls = []

    async def fake_call(agent_id, method, params=None, timeout=30.0):
        calls.append((agent_id, method, params or {}))
        if method == "script.load":
            return {"ok": True, "script_id": params["script_id"]}
        if method == "script.start":
            return {"ok": True, "script_id": params["script_id"], "state": "running"}
        if method == "script.status":
            return {"running": False, "state": "finished", "result": 42, "duration_ms": 7}
        if method == "script.stop":
            return {"ok": True, "stopped": True}
        return {}

    reg.call = fake_call  # type: ignore[method-assign]
    from phonectl.agent_protocol import Hello
    reg.register(Hello.model_validate(hello_msg("and-1", "dev-1")), lambda m: None)
    reg.register(Hello.model_validate(hello_msg("and-2", "dev-2")), lambda m: None)
    r = c.post("/groups/adhoc/scripts/run", headers=H(), json={
        "device_ids": ["dev-1", "dev-2"], "source": "params.n * 2", "params": {"n": 21}, "wait_s": 1})
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] == 2 and data["failed"] == 0 and data["script_id"].startswith("grp-")
    assert {x["agent_id"] for x in data["results"]} == {"and-1", "and-2"}
    assert all(x["result"] == 42 and x["state"] == "finished" for x in data["results"])
    loads = [p for a, m, p in calls if m == "script.load"]
    assert len(loads) == 2 and all(p["script_id"] == data["script_id"] for p in loads)
    assert all(p["params"] == {"n": 21} for p in loads)
    # 预加载 script_id 只 start 不 load
    calls.clear()
    r2 = c.post("/groups/adhoc/scripts/run", headers=H(), json={
        "device_ids": ["dev-1"], "script_id": "preloaded-1", "wait_s": 0})
    assert r2.status_code == 200 and r2.json()["script_id"] == "preloaded-1"
    assert [m for a, m, p in calls] == ["script.start", "script.status"]
    # 非 Agent 设备计入 failed
    r3 = c.post("/groups/adhoc/scripts/run", headers=H(), json={
        "device_ids": ["dev-1", "iphone-x"], "source": "1", "wait_s": 0})
    assert r3.json()["ok"] == 1 and r3.json()["failed"] == 1
    # 空 device_ids = 全部在线 Agent
    calls.clear()
    r4 = c.post("/groups/all/scripts/run", headers=H(), json={"source": "1", "wait_s": 0})
    assert r4.json()["ok"] == 2
    # stop 扇出
    calls.clear()
    r5 = c.post("/groups/adhoc/scripts/stop", headers=H(), json={
        "device_ids": ["dev-1", "dev-2"], "script_id": data["script_id"]})
    assert r5.status_code == 200 and r5.json()["ok"] == 2
    stops = [(a, p["script_id"]) for a, m, p in calls if m == "script.stop"]
    assert stops == [("and-1", data["script_id"]), ("and-2", data["script_id"])]
