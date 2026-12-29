from __future__ import annotations

import base64
import io

import pytest
from PIL import Image

from phonectl.agents.registry import AgentOfflineError
from phonectl.devices.drivers.agent import AgentDriver
from phonectl.devices.drivers.base import DriverError


def png_bytes(color=(255, 0, 0)):
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), color).save(buf, format="PNG")
    return buf.getvalue()


def jpeg_bytes(color=(0, 255, 0)):
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), color).save(buf, format="JPEG")
    return buf.getvalue()


class FakeRegistry:
    def __init__(self):
        self.calls: list[tuple] = []
        self.error: Exception | None = None
        self.responses: dict[str, object] = {}
        self.agents = [{
            "agent_id": "a1", "name": "box", "version": "0.1.0",
            "devices": [{
                "id": "d1", "platform": "android", "name": "SM S931U",
                "modes": ["accessibility"], "capabilities": ["node"],
                "model": "SM-S931U", "os_version": "15",
            }, {"id": "d2", "platform": "ios", "name": "iPhone"}],
        }]

    def list_agents(self):
        return self.agents

    def call_device_sync(self, device_id, method, params=None, timeout=30.0):
        self.calls.append((device_id, method, dict(params or {}), timeout))
        if self.error is not None:
            raise self.error
        if method in self.responses:
            return self.responses[method]
        return {"ok": True}


def test_list_devices_maps_agent_devices():
    reg = FakeRegistry()
    drv = AgentDriver(reg)  # type: ignore[arg-type]
    devs = drv.list_devices()
    assert [d.id for d in devs] == ["d1", "d2"]
    assert devs[0].platform == "android" and devs[0].state == "ready"
    assert devs[0].meta["remote"] is True and devs[0].meta["agent_id"] == "a1"
    assert devs[0].meta["modes"] == ["accessibility"]
    assert devs[1].platform == "ios"


def test_actions_and_observe_mapping():
    reg = FakeRegistry()
    drv = AgentDriver(reg)  # type: ignore[arg-type]
    reg.responses["device.observe"] = {"width": 1080, "height": 2340, "screen_text": "Menu",
                                       "nodes": [{"label": "Menu", "rect": [0, 0, 10, 10]}]}
    obs = drv.observe("d1")
    assert obs.device_id == "d1" and obs.width == 1080 and obs.screen_text == "Menu"
    assert obs.nodes[0]["label"] == "Menu"
    drv.tap("d1", 0.5, 0.25)
    drv.swipe("d1", 0.5, 0.8, 0.5, 0.2, 250)
    drv.type_text("d1", "你好")
    drv.press("d1", "home")
    drv.launch("d1", "com.example.app")
    reg.responses["device.screen_size"] = {"width": 1080, "height": 2400}
    assert drv.screen_size("d1") == (1080, 2400)
    methods = [(m, p) for _, m, p, _ in reg.calls]
    assert ("ui.tap", {"x": 0.5, "y": 0.25, "norm": True}) in methods
    assert ("ui.swipe", {"x1": 0.5, "y1": 0.8, "x2": 0.5, "y2": 0.2,
                         "duration_ms": 250, "norm": True}) in methods
    assert ("ui.text", {"text": "你好"}) in methods
    assert ("ui.press", {"key": "home"}) in methods
    assert ("app.launch", {"bundle": "com.example.app"}) in methods


def test_screenshot_and_jpeg_conversion():
    reg = FakeRegistry()
    drv = AgentDriver(reg)  # type: ignore[arg-type]
    png = png_bytes()
    reg.responses["device.screenshot"] = {"format": "png", "data_b64": base64.b64encode(png).decode()}
    assert drv.screenshot("d1") == png
    jpg = drv.screenshot_jpeg("d1")
    assert jpg.startswith(b"\xff\xd8")

    jpeg = jpeg_bytes()
    reg.responses["device.screenshot"] = {"format": "jpeg", "data_b64": base64.b64encode(jpeg).decode()}
    assert drv.screenshot_jpeg("d2") == jpeg
    assert drv.screenshot("d1").startswith(b"\x89PNG")
    reg.responses["device.screenshot"] = {"format": "png"}
    with pytest.raises(DriverError):
        drv.screenshot("d1")


def test_repair_and_error_wrapping():
    reg = FakeRegistry()
    drv = AgentDriver(reg)  # type: ignore[arg-type]
    reg.responses["device.repair"] = {"ok": True}
    assert drv.repair("d1", rebuild=True) is True
    reg.responses["device.repair"] = {"ok": False}
    assert drv.repair("d1") is False

    reg.error = AgentOfflineError("device offline")
    with pytest.raises(DriverError) as ei:
        drv.tap("d1", 0.1, 0.1)
    assert "offline" in str(ei.value)
    assert drv.repair("d1") is False


def test_screenshot_jpeg_prefers_registry_stream_frame():
    reg = FakeRegistry()
    reg.responses["device.screenshot"] = {"format": "jpeg", "data_b64": ""}
    calls_before = len(reg.calls)
    reg.stream_frame = lambda device_id, max_age=3.0: b"\xff\xd8STREAM\xff\xd9"  # type: ignore[attr-defined]
    drv = AgentDriver(reg)  # type: ignore[arg-type]
    assert drv.screenshot_jpeg("d1") == b"\xff\xd8STREAM\xff\xd9"
    assert len(reg.calls) == calls_before, "有流帧时不应再走 device.screenshot RPC"
    reg.stream_frame = lambda device_id, max_age=3.0: None  # type: ignore[attr-defined]
    jpeg = jpeg_bytes()
    reg.responses["device.screenshot"] = {"format": "jpeg", "data_b64": base64.b64encode(jpeg).decode()}
    assert drv.screenshot_jpeg("d1") == jpeg


def test_screenshot_jpeg_fallback_rpc_cached_briefly():
    reg = FakeRegistry()
    jpeg = jpeg_bytes()
    reg.responses["device.screenshot"] = {"format": "jpeg", "data_b64": base64.b64encode(jpeg).decode()}
    reg.stream_frame = lambda device_id, max_age=3.0: None  # type: ignore[attr-defined]
    drv = AgentDriver(reg)  # type: ignore[arg-type]
    assert drv.screenshot_jpeg("d1") == jpeg
    assert drv.screenshot_jpeg("d1") == jpeg
    assert len([c for c in reg.calls if c[1] == "device.screenshot"]) == 1, "1s 内不重复走 RPC"
