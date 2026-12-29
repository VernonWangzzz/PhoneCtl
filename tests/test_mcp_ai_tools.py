from __future__ import annotations

import json

import pytest

from phonectl.config import Config
from phonectl.devices.pool import DevicePool
from phonectl.perceive.chain import PerceiveChain
from phonectl.perceive.tree import TreePerceiver
from phonectl.server.mcp import build_mcp
from phonectl.service import AppState
from tests.conftest import FakeDriver

NEW_TOOLS = {"list_devices", "observe_many", "tap_text_many", "broadcast_action"}


@pytest.fixture
def env(tmp_path):
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path)
    cfg.ensure_dirs()
    drv = FakeDriver()
    state = AppState(cfg, pool=DevicePool([drv]), chain=PerceiveChain([TreePerceiver()]))
    state.refresh_devices()
    return {"state": state, "driver": drv, "server": build_mcp(state)}


def _payload(res) -> dict:
    parts = [getattr(item, "text", "") for item in getattr(res, "content", []) or []]
    raw = "\n".join(p for p in parts if p)
    return json.loads(raw)


async def test_new_multi_and_dry_run_tools_registered(env):
    names = {t.name for t in await env["server"].list_tools()}
    assert NEW_TOOLS <= names
    tap_text = next(t for t in await env["server"].list_tools() if t.name == "tap_text")
    schema = getattr(tap_text, "input_schema", None) or getattr(tap_text, "inputSchema", {})
    assert "dry_run" in (schema.get("properties") or {})


async def test_list_devices_includes_alias_and_groups(env):
    store_path = env["state"].cfg.data_root / "groups.json"
    store_path.write_text(json.dumps({"aliases": {"fake-1": "测试机"}, "groups": {"g1": ["fake-1"]}},
                                     ensure_ascii=False))
    data = _payload(await env["server"].call_tool("list_devices", {}))
    assert data["devices"][0]["id"] == "fake-1"
    assert data["devices"][0].get("alias") == "测试机"
    assert data["groups"]["g1"] == ["fake-1"]


async def test_single_device_default_for_multi_tools(env):
    data = _payload(await env["server"].call_tool("observe_many", {}))
    assert data["ok"] == 1 and data["total"] == 1
    assert data["devices"][0]["device_id"] == "fake-1"
    assert "Add To Cart" in data["devices"][0]["screen_text"]


async def test_multi_tools_require_selector_when_multiple_devices(env, tmp_path):
    drv2 = FakeDriver(device_id="fake-2")
    state = env["state"]
    state.pool.drivers.append(drv2)
    state.refresh_devices()
    srv = env["server"]
    res = _payload(await srv.call_tool("observe_many", {}))
    assert res["ok"] is False and "选择器" in res["error"]
    # 显式选择器正常工作
    data = _payload(await srv.call_tool("observe_many", {"devices": {"mode": "all"}}))
    assert data["total"] == 2 and data["ok"] == 2


async def test_dry_run_write_tools_do_not_touch_device(env):
    s = env["server"]
    drv = env["driver"]
    res = _payload(await s.call_tool("tap_text", {"device_id": "fake-1", "target": "Menu", "dry_run": True}))
    assert res["dry_run"] is True and res["planned"] == "tap_text"
    assert res["bbox"] and res["bbox"]["w"] > 0 and "source" in res
    assert drv.taps == []
    res = _payload(await s.call_tool("tap_xy", {"device_id": "fake-1", "x": 0.5, "y": 0.5, "dry_run": True}))
    assert res["dry_run"] is True and drv.taps == []
    res = _payload(await s.call_tool("swipe", {"device_id": "fake-1", "x1": 0.1, "y1": 0.9, "x2": 0.1, "y2": 0.1,
                                                "dry_run": True}))
    assert res["planned"] == "swipe" and drv.swipes == []
    res = _payload(await s.call_tool("type_text", {"device_id": "fake-1", "text": "hello", "dry_run": True}))
    assert res["planned"] == "type_text" and drv.typed == []


async def test_tap_text_many_dry_run_and_real(env):
    s = env["server"]
    drv = env["driver"]
    res = _payload(await s.call_tool("tap_text_many", {"target": "Menu", "dry_run": True}))
    assert res["dry_run"] is True and res["ok"] == 1 and drv.taps == []
    res = _payload(await s.call_tool("tap_text_many", {"target": "Menu"}))
    assert res["ok"] == 1 and len(drv.taps) == 1


async def test_tap_text_many_missing_target_does_not_tap(env):
    s = env["server"]
    drv = env["driver"]
    res = _payload(await s.call_tool("tap_text_many", {"target": "NoSuchLabel"}))
    assert res["ok"] == 0 and res["failed"] == 1
    assert "error" in res["results"][0]
    assert drv.taps == []


async def test_broadcast_action_dry_run_and_press(env):
    s = env["server"]
    drv = env["driver"]
    res = _payload(await s.call_tool("broadcast_action", {"action": "tap", "x": 0.5, "y": 0.5, "dry_run": True}))
    assert res["dry_run"] is True and res["results"][0]["planned"] == "tap"
    assert drv.taps == []
    res = _payload(await s.call_tool("broadcast_action", {"action": "press", "key": "home"}))
    assert res["ok"] == 1 and drv.pressed == ["home"]
    res = _payload(await s.call_tool("broadcast_action", {"action": "tap", "x": 0.5, "y": 0.5}))
    assert res["ok"] == 1 and len(drv.taps) == 1


async def test_selector_unknown_device_errors(env):
    res = _payload(await env["server"].call_tool("observe_many",
                                                 {"devices": {"mode": "ids", "device_ids": ["nope"]}}))
    assert res["ok"] is False
    assert "nope" in res["error"] or "未知" in res["error"]


async def test_observe_include_image_and_screenshot_image_content(env):
    s = env["server"]
    res = await s.call_tool("observe", {"device_id": "fake-1", "include_image": True})
    types = [getattr(c, "type", None) for c in res.content]
    assert "image" in types and "text" in types
    text_block = next(c for c in res.content if getattr(c, "type", None) == "text")
    data = json.loads(text_block.text)
    assert "screen_text" in data and "nodes" in data
    img = next(c for c in res.content if getattr(c, "type", None) == "image")
    mime = getattr(img, "mime_type", None) or getattr(img, "mimeType", "")
    assert mime == "image/png" and len(getattr(img, "data", "")) > 0

    res2 = await s.call_tool("screenshot", {"device_id": "fake-1"})
    types2 = [getattr(c, "type", None) for c in res2.content]
    assert "image" in types2 and "text" in types2
    meta = json.loads(next(c for c in res2.content if getattr(c, "type", None) == "text").text)
    assert meta["bytes"] > 0 and meta["path"].endswith(".png")


async def test_image_format_magic_bytes():
    from phonectl.server.mcp import _image_format

    assert _image_format(b"\x89PNG\r\n\x1a\n" + b"0" * 8) == "png"
    assert _image_format(b"\xff\xd8\xff\xe0" + b"0" * 8) == "jpeg"
    assert _image_format(b"RIFF\x00\x00\x00\x00WEBPVP8 ") == "webp"
    assert _image_format(b"GIF89a") == "gif"
    with pytest.raises(ValueError):
        _image_format(b"not-an-image")


async def test_mcp_token_guard_header_and_query():
    from phonectl.server.mcp import TokenGuard

    called: list[str] = []

    async def inner(scope, receive, send):
        called.append(scope.get("path", ""))

    guard = TokenGuard(inner, "secret-token")

    async def call(scope) -> list[dict]:
        sent: list[dict] = []

        async def send(msg):
            sent.append(msg)

        await guard(scope, None, send)
        return sent

    sent = await call({"type": "http", "path": "/mcp", "headers": []})
    assert sent[0]["status"] == 401 and called == []

    sent = await call({"type": "http", "path": "/mcp", "headers": [(b"x-phonectl-token", b"secret-token")]})
    assert sent == [] and called == ["/mcp"]

    await call({"type": "http", "path": "/mcp", "headers": [], "query_string": b"token=secret-token"})
    assert called == ["/mcp", "/mcp"]

    sent = await call({"type": "http", "path": "/mcp", "headers": [(b"x-phonectl-token", b"wrong")]})
    assert sent[0]["status"] == 401 and called == ["/mcp", "/mcp"]

    sent = await call({"type": "lifespan"})
    assert sent == [] and called == ["/mcp", "/mcp", ""]
