from __future__ import annotations

import asyncio
import json
import threading
import time

import pytest

from phonectl.agent_protocol import Hello
from phonectl.agents.registry import (
    AgentCallError,
    AgentOfflineError,
    AgentRegistry,
    AgentTimeoutError,
)


def hello(agent_id="a1", device_id="d1", platform="android", modes=None):
    return Hello.model_validate({
        "type": "hello",
        "agent_id": agent_id,
        "name": "Agent one",
        "version": "0.1.0",
        "devices": [{
            "id": device_id,
            "platform": platform,
            "name": "Test Device",
            "width": 1080,
            "height": 2340,
            "modes": modes or ["accessibility"],
            "capabilities": ["node", "stream"],
        }],
        "capabilities": ["stream.h264"],
        "js_runtime": "rhino",
    })


async def test_registry_register_maps_device_and_roundtrip():
    reg = AgentRegistry()
    sent: list[dict] = []

    async def send(msg):
        sent.append(msg)

    info = reg.register(hello(), send)
    assert info["agent_id"] == "a1" and info["online"] is True
    assert reg.agent_for_device("d1") == "a1"
    assert reg.device_ids() == ["d1"]
    assert reg.list_agents()[0]["devices"][0]["modes"] == ["accessibility"]
    assert reg.get("a1")["js_runtime"] == "rhino"

    task = asyncio.create_task(reg.call_device("d1", "device.screen_size", timeout=2))
    for _ in range(50):
        if sent:
            break
        await asyncio.sleep(0.01)
    assert sent and sent[0]["type"] == "call"
    assert sent[0]["method"] == "device.screen_size"
    assert sent[0]["params"]["device_id"] == "d1"
    assert sent[0]["timeout_ms"] == 2000
    reg.resolve("a1", {"type": "result", "id": sent[0]["id"], "ok": True,
                       "data": {"width": 1080, "height": 2340}})
    assert await task == {"width": 1080, "height": 2340}


async def test_registry_call_errors_and_timeout():
    reg = AgentRegistry()
    sent: list[dict] = []

    async def send(msg):
        sent.append(msg)

    reg.register(hello(), send)
    task = asyncio.create_task(reg.call_device("d1", "ui.tap", {"x": 0.5, "y": 0.5}, timeout=2))
    await asyncio.sleep(0)
    reg.resolve("a1", {"type": "result", "id": sent[0]["id"], "ok": False,
                       "error": {"code": "permission_denied", "message": "no accessibility"}})
    with pytest.raises(AgentCallError) as ei:
        await task
    assert ei.value.code == "permission_denied"

    with pytest.raises(AgentTimeoutError):
        await reg.call_device("d1", "device.screenshot", timeout=0.05)
    with pytest.raises(AgentOfflineError):
        await reg.call_device("nope", "device.info")


async def test_registry_unregister_fails_pending_and_clears_device():
    reg = AgentRegistry()

    async def send(msg):
        pass

    reg.register(hello(), send)
    task = asyncio.create_task(reg.call_device("d1", "device.observe", timeout=2))
    await asyncio.sleep(0)
    reg.unregister("a1")
    with pytest.raises(AgentOfflineError):
        await task
    assert reg.get("a1") is None
    assert reg.agent_for_device("d1") is None


async def test_registry_events_ping_and_duplicate_device_transfer():
    reg = AgentRegistry()

    async def send(msg):
        pass

    reg.register(hello("a1", "d1"), send)
    reg.register(hello("a2", "d1"), send)
    assert reg.agent_for_device("d1") == "a2"
    assert reg.get("a1")["devices"] == []
    out = await reg.handle_message("a2", json.dumps({"type": "ping"}))
    assert out == {"type": "pong"}
    await reg.handle_message("a2", json.dumps({"type": "event", "event": "log",
                                               "device_id": "d1", "payload": {"line": "hello"}}))
    evs = reg.events("a2")
    assert evs[-1]["event"] == "log" and evs[-1]["payload"]["line"] == "hello"
    # 后续重复 hello 不应改变注册表，只回错误提示
    bad = await reg.handle_message("a2", json.dumps({"type": "hello", "agent_id": "a2"}))
    assert bad["type"] == "error" and bad["error"]["code"] == "bad_request"
    with pytest.raises(Exception):
        await reg.handle_message("a2", "{broken")


def test_registry_sync_call_from_other_thread():
    """AgentDriver 同步接口通过注册表事件循环线程调用 Agent（WS 客户端常见线程模型）。"""
    reg = AgentRegistry()
    ready = threading.Event()
    loop_holder: dict[str, asyncio.AbstractEventLoop] = {}

    async def fake_send(msg):
        if msg.get("type") == "call":
            loop = asyncio.get_running_loop()

            def reply():
                if msg["method"] == "device.screen_size":
                    reg.resolve("sync-agent", {"type": "result", "id": msg["id"], "ok": True,
                                               "data": {"width": 1080, "height": 2400}})
                else:
                    reg.resolve("sync-agent", {"type": "result", "id": msg["id"], "ok": True,
                                               "data": {"ok": True}})

            loop.call_soon(reply)

    def run_loop():
        loop = asyncio.new_event_loop()
        loop_holder["loop"] = loop
        asyncio.set_event_loop(loop)

        async def setup():
            reg.register(hello("sync-agent", "sync-dev"), fake_send)

        loop.run_until_complete(setup())
        ready.set()
        loop.run_forever()

    th = threading.Thread(target=run_loop, daemon=True)
    th.start()
    assert ready.wait(3)
    try:
        assert reg.call_device_sync("sync-dev", "device.screen_size", timeout=2) == {
            "width": 1080, "height": 2400}
        assert reg.call_device_sync("sync-dev", "ui.tap", {"x": 0.1, "y": 0.2}, timeout=2) == {"ok": True}
        assert reg.agent_for_device("sync-dev") == "sync-agent"
    finally:
        loop_holder["loop"].call_soon_threadsafe(loop_holder["loop"].stop)
        th.join(timeout=3)


async def test_registry_binary_frames_h264_and_jpeg_and_cleanup():
    from phonectl.agent_protocol import BinaryFrame, FrameKind, pack_frame

    class FakeDecoder:
        def __init__(self):
            self.fed = []
            self.closed = False

        def feed(self, data):
            self.fed.append(data)

        def fresh(self, max_age=3.0):
            return b"\xff\xd8DECODED\xff\xd9" if self.fed else None

        def close(self):
            self.closed = True

    dec = FakeDecoder()
    reg = AgentRegistry(stream_decoder_factory=lambda: dec)

    async def send(msg):
        pass

    reg.register(hello("a1", "d1", "android"), send)
    h264 = BinaryFrame(kind=int(FrameKind.H264), payload=b"\x00\x00\x00\x01\x67abc", width=540, height=1170, seq=1)
    reg.handle_binary("a1", pack_frame(h264))
    assert dec.fed == [b"\x00\x00\x00\x01\x67abc"]
    assert reg.stream_frame("d1") == b"\xff\xd8DECODED\xff\xd9"

    jpg = b"\xff\xd8\xff\xd9"
    reg.handle_binary("a1", pack_frame(BinaryFrame(kind=int(FrameKind.JPEG), payload=jpg)))
    assert reg.stream_frame("d1") == jpg
    with pytest.raises(Exception):
        reg.handle_binary("a1", b"\x00\x01")  # 帧头不完整
    reg.unregister("a1")
    assert dec.closed is True
    assert reg.stream_frame("d1") is None
