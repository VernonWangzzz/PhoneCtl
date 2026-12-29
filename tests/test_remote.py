from __future__ import annotations

import asyncio
import base64
import json
import threading
import time

import pytest

from phonectl.config import Config
from phonectl.devices.pool import DevicePool
from phonectl.perceive.chain import PerceiveChain
from phonectl.perceive.tree import TreePerceiver
from phonectl.remote.agent import RemoteAgent, dispatch
from phonectl.remote.registry import RemoteRegistry
from phonectl.server.app import create_app
from phonectl.service import AppState
from tests.conftest import FakeDriver
from fastapi.testclient import TestClient

TOKEN = "test-token"


def H():
    return {"X-PhoneCtl-Token": TOKEN}


@pytest.fixture
def ws_env(tmp_path):
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path)
    cfg.ensure_dirs()
    drv = FakeDriver()
    st = AppState(cfg, pool=DevicePool([drv]), chain=PerceiveChain([TreePerceiver()]))
    st.refresh_devices()
    (tmp_path / "flows.json").write_text(json.dumps({"demo": {"steps": ["tap Menu", "observe"]}}))
    return {"client": TestClient(create_app(st, TOKEN)), "token": TOKEN, "state": st}


@pytest.fixture
def state(tmp_path):
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path)
    cfg.ensure_dirs()
    drv = FakeDriver()
    (tmp_path / "flows.json").write_text(json.dumps({"demo": {"steps": ["tap Menu", "observe"]}}))
    st = AppState(cfg, pool=DevicePool([drv]), chain=PerceiveChain([TreePerceiver()]))
    st.refresh_devices()
    return {"state": st, "driver": drv, "flows": str(tmp_path / "flows.json")}


def test_dispatch_core_methods(state):
    st, drv = state["state"], state["driver"]
    assert dispatch(st, "list_devices")[0]["id"] == "fake-1"
    obs = dispatch(st, "observe", {"device_id": "fake-1"})
    assert obs["width"] == 402 and obs["nodes"]
    loc = dispatch(st, "find", {"device_id": "fake-1", "target": "Add To Cart"})
    assert loc["source"] == "tree"
    dispatch(st, "tap_text", {"device_id": "fake-1", "target": "Menu"})
    assert len(drv.taps) == 1
    dispatch(st, "tap_xy", {"device_id": "fake-1", "x": 0.5, "y": 0.5})
    dispatch(st, "swipe", {"device_id": "fake-1", "x1": 0.5, "y1": 0.7, "x2": 0.5, "y2": 0.3})
    dispatch(st, "type_text", {"device_id": "fake-1", "text": "hi"})
    assert drv.typed == ["hi"]
    assert dispatch(st, "wait_text", {"device_id": "fake-1", "text": "Pickup", "timeout": 0.5}) == {"found": True}
    shot = dispatch(st, "screenshot", {"device_id": "fake-1"})
    assert base64.b64decode(shot["b64"]).startswith(b"\x89PNG")
    flows = dispatch(st, "flows_list", {"flows": state["flows"]})
    assert flows[0]["name"] == "demo"
    res = dispatch(st, "run_flow", {"device_id": "fake-1", "flow_name": "demo", "flows": state["flows"]})
    assert res["ok"] is True
    with pytest.raises(ValueError):
        dispatch(st, "nope")


async def test_registry_call_roundtrip():
    reg = RemoteRegistry()
    sent = []

    async def send(text):
        sent.append(json.loads(text))

    reg.register("a1", "box", send, devices=[])
    task = asyncio.create_task(reg.call("a1", "observe", {"device_id": "d1"}, timeout=2))
    for _ in range(20):
        if sent:
            break
        await asyncio.sleep(0.01)
    assert sent[0]["type"] == "call" and sent[0]["method"] == "observe"
    reg.resolve("a1", {"type": "result", "id": sent[0]["id"], "ok": True, "result": {"nodes": []}})
    assert await task == {"nodes": []}


async def test_registry_agent_disconnect_fails_pending():
    reg = RemoteRegistry()

    async def send(text):
        pass

    reg.register("a2", "box", send)
    task = asyncio.create_task(reg.call("a2", "x", timeout=2))
    await asyncio.sleep(0)
    reg.unregister("a2")
    with pytest.raises(RuntimeError):
        await task
    assert reg.get("a2") is None


async def test_registry_unknown_and_timeout():
    reg = RemoteRegistry()
    with pytest.raises(KeyError):
        await reg.call("nope", "x")

    async def send(text):
        pass

    reg.register("a3", "box", send)
    with pytest.raises((TimeoutError, asyncio.TimeoutError)):
        await reg.call("a3", "x", timeout=0.05)


def test_ws_agent_roundtrip(ws_env):
    """用真实 uvicorn + websockets 同步客户端验证（TestClient 的 WS 与 HTTP 不在同一 loop）。"""
    import socket

    import httpx
    import uvicorn
    from websockets.sync.client import connect

    cfg = ws_env["state"].cfg
    app = create_app(ws_env["state"], TOKEN)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            if httpx.get(base + "/health", timeout=1).status_code == 200:
                break
        except Exception:  # noqa: BLE001
            time.sleep(0.05)
    else:
        raise AssertionError("server did not start")

    try:
        with connect(f"ws://127.0.0.1:{port}/agent/ws?token={TOKEN}&name=box") as ws:
            ws.send(json.dumps({"type": "register", "agent_id": "a1", "name": "box",
                                "devices": [{"id": "d1", "platform": "ios", "state": "ready", "name": "iPhone"}]}))
            assert json.loads(ws.recv())["type"] == "registered"
            agents = httpx.get(base + "/remote/agents", headers=H()).json()
            assert agents[0]["agent_id"] == "a1" and agents[0]["devices"][0]["id"] == "d1"

            out = {}

            def call():
                out["r"] = httpx.post(base + "/remote/agents/a1/call", headers=H(),
                                      json={"method": "observe", "params": {"device_id": "d1"}},
                                      timeout=10).json()

            t = threading.Thread(target=call)
            t.start()
            msg = json.loads(ws.recv())
            assert msg["type"] == "call" and msg["method"] == "observe"
            ws.send(json.dumps({"type": "result", "id": msg["id"], "ok": True, "result": {"nodes": [1]}}))
            t.join(10)
            assert out["r"]["ok"] is True and out["r"]["result"] == {"nodes": [1]}
        time.sleep(0.2)
        assert httpx.get(base + "/remote/agents", headers=H()).json() == []
    finally:
        server.should_exit = True
        th.join(5)


def test_ws_rejects_bad_token():
    import socket

    import uvicorn
    from websockets.sync.client import connect

    from phonectl.devices.pool import DevicePool
    from phonectl.perceive.chain import PerceiveChain
    from phonectl.perceive.tree import TreePerceiver

    from pathlib import Path

    cfg = Config(data_root=Path("/tmp"), templates_dir=Path("/tmp"), profiles_dir=Path("/tmp"))
    st = AppState(cfg, pool=DevicePool([FakeDriver()]), chain=PerceiveChain([TreePerceiver()]))
    app = create_app(st, TOKEN)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    import uvicorn
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    time.sleep(0.8)
    try:
        with pytest.raises(Exception):
            with connect(f"ws://127.0.0.1:{port}/agent/ws?token=wrong"):
                pass
    finally:
        server.should_exit = True
        th.join(5)


def test_remote_agent_url():
    a = RemoteAgent(None, "ws://127.0.0.1:8840/agent/ws", "tok", name="mac book")
    assert a._url() == "ws://127.0.0.1:8840/agent/ws?token=tok&name=mac%20book"
    assert a.agent_id.startswith("mac book-")
