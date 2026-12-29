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

EXPECTED = {
    "devices_list", "observe", "find", "tap_text", "tap_xy", "swipe", "type_text",
    "wait_text", "run_flow", "run_status", "flows_list", "screenshot",
    "record_start", "record_stop", "runs_diff",
}


@pytest.fixture
def env(tmp_path):
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path)
    cfg.ensure_dirs()
    drv = FakeDriver()
    state = AppState(cfg, pool=DevicePool([drv]), chain=PerceiveChain([TreePerceiver()]))
    state.refresh_devices()
    flows = tmp_path / "flows.json"
    flows.write_text(json.dumps({"demo": {"steps": ["tap Menu", "observe"]}}, ensure_ascii=False))
    return {"state": state, "driver": drv, "server": build_mcp(state), "flows": str(flows)}


def _text(res) -> str:
    parts = []
    for item in getattr(res, "content", []) or []:
        t = getattr(item, "text", None)
        if t is not None:
            parts.append(t)
    return "\n".join(parts) if parts else str(res)


async def test_tools_registered(env):
    tools = await env["server"].list_tools()
    names = {t.name for t in tools}
    assert EXPECTED <= names, f"missing: {EXPECTED - names}"


async def test_devices_and_find_and_tap(env):
    s = env["server"]
    out = _text(await s.call_tool("devices_list", {}))
    assert "fake-1" in out
    res = await s.call_tool("find", {"device_id": "fake-1", "target": "Add To Cart"})
    assert "tree" in _text(res) and "confidence" in _text(res)
    await s.call_tool("tap_text", {"device_id": "fake-1", "target": "Menu"})
    assert len(env["driver"].taps) == 1


async def test_observe_and_flows_list(env):
    s = env["server"]
    res = _text(await s.call_tool("observe", {"device_id": "fake-1"}))
    assert "Add To Cart" in res and "nodes" in res
    flows = _text(await s.call_tool("flows_list", {"flows": env["flows"]}))
    assert "demo" in flows


async def test_run_flow_wait_true(env):
    s = env["server"]
    res = _text(await s.call_tool("run_flow", {"flow_name": "demo", "device_id": "fake-1",
                                               "flows": env["flows"], "wait": True}))
    assert "demo" in res and '"ok":true' in res


async def test_record_roundtrip(env):
    s = env["server"]
    await s.call_tool("record_start", {})
    env["state"].recorder.record("tap", label="Menu")
    env["state"].recorder.record("observe")
    out = _text(await s.call_tool("record_stop", {"name": "rec"}))
    assert "tap Menu" in out
    saved = json.loads((env["state"].cfg.profiles_dir / "rec.json").read_text())
    assert saved["rec"]["steps"][0]["op"] == "tap Menu"


async def test_screenshot_tool(env):
    s = env["server"]
    out = _text(await s.call_tool("screenshot", {"device_id": "fake-1"}))
    assert "path" in out and ".png" in out
