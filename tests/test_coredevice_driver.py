"""tests/test_coredevice_driver.py — CoreDeviceDriver 与 CompositeDriver 兜底路由。"""
from __future__ import annotations


import pytest

from phonectl.devices.drivers.base import DriverError
from phonectl.devices.drivers.composite import CompositeDriver
from phonectl.devices.drivers.coredevice import CoreDeviceDriver
from phonectl.models import Device

JPEG = b"\xff\xd8\xff\xe0fake\xff\xd9"


class FakeCapture:
    def __init__(self):
        self.closed = 0
        self.qualities = []

    def frame_jpeg(self, quality=60):
        self.qualities.append(quality)
        return JPEG

    def close(self):
        self.closed += 1


class FakeTransport:
    def __init__(self):
        self.calls = []
        self.closed = 0

    def call(self, cmd):
        self.calls.append(dict(cmd))
        if cmd["cmd"] == "status":
            return {"ok": True, "screen_w": 1206, "screen_h": 2622, "ios_version": "26.2.1"}
        return {"ok": True}

    def close(self):
        self.closed += 1


def _driver(**kw):
    cap, tr = FakeCapture(), FakeTransport()
    lister = kw.pop("lister", lambda: [
        Device(id="UDID-L", platform="ios", name="TestPhoneB", state="ready"),
    ])
    d = CoreDeviceDriver(
        lister=lister,
        transport_factory=lambda udid: tr,
        capture_factory=lambda udid: cap,
        ocr_fn=lambda shot: "设置\n通用",
        **kw,
    )
    return d, cap, tr


def test_coredevice_driver_screenshot_observe_and_actions():
    d, cap, tr = _driver()
    devs = d.list_devices()
    assert [x.id for x in devs] == ["UDID-L"] and devs[0].state == "ready"
    assert d.device_flags("UDID-L") == (False, False)
    d.screenshot_jpeg("UDID-L", 55)
    assert cap.qualities == [55]
    obs = d.observe("UDID-L")
    assert obs.nodes == [] and "设置" in obs.screen_text and obs.width == 1206 and obs.height == 2622
    # 归一化坐标 -> 像素
    d.tap("UDID-L", 0.5, 0.5)
    assert tr.calls[-1] == {"cmd": "tap", "x": 603, "y": 1311}
    d.tap("UDID-L", 10, 20, norm=False)
    assert tr.calls[-1] == {"cmd": "tap", "x": 10, "y": 20}
    d.swipe("UDID-L", 0.1, 0.2, 0.3, 0.4, 250)
    assert tr.calls[-1] == {"cmd": "swipe", "x1": 121, "y1": 524, "x2": 362, "y2": 1049, "ms": 250}
    d.press("UDID-L", "home")
    assert tr.calls[-1] == {"cmd": "key", "system": "home"}
    d.type_text("UDID-L", "abc")
    assert tr.calls[-1] == {"cmd": "text", "text": "abc"}
    d.press("UDID-L", "back")
    assert tr.calls[-1]["cmd"] == "swipe"
    with pytest.raises(DriverError):
        d.press("UDID-L", "wat")
    d.close()
    assert cap.closed == 1 and tr.closed == 1


def test_coredevice_driver_error_and_launch():
    class BadTransport(FakeTransport):
        def call(self, cmd):
            self.calls.append(dict(cmd))
            return {"ok": False, "error": "coredevice_type_unsupported: 需要 iOS 27+"}

    tr = BadTransport()
    d = CoreDeviceDriver(lister=lambda: [], transport_factory=lambda u: tr,
                         capture_factory=lambda u: FakeCapture(),
                         launcher=lambda args, timeout: "ignored")
    with pytest.raises(DriverError, match="iOS 27"):
        d.type_text("U", "abc")
    d.launch("U", "com.apple.Preferences")


def test_coredevice_driver_launch_failure():
    def boom(args, timeout):
        raise RuntimeError("launch failed")
    d = CoreDeviceDriver(lister=lambda: [], transport_factory=lambda u: FakeTransport(),
                         capture_factory=lambda u: FakeCapture(), launcher=boom)
    with pytest.raises(DriverError, match="launch"):
        d.launch("U", "com.apple.Preferences")


class _WdaStub:
    platform = "ios"

    def __init__(self, devices, flags, fallback=False):
        self._devices = devices
        self._flags = flags
        self.fallback = fallback
        self._calls = []

    def list_devices(self):
        out = []
        for d in self._devices:
            out.append(d.model_copy(deep=True) if hasattr(d, "model_copy") else Device(**d.model_dump()))
        return out

    def device_flags(self, did):
        return self._flags.get(did, (False, False))

    def screenshot_jpeg(self, did, quality=60):
        self._calls.append(("screenshot_jpeg", did))
        return b"wda"

    def screenshot(self, did):
        self._calls.append(("screenshot", did))
        return b"wda"

    def observe(self, did):
        from phonectl.models import Observation
        self._calls.append(("observe", did))
        return Observation(device_id=did)


def test_composite_prefers_ready_wda_and_coredevice_fallback():
    wda = _WdaStub(
        [Device(id="IRON", platform="ios", name="设备 A", state="ready"),
         Device(id="L", platform="ios", name="L", state="ready")],
        {"IRON": (False, True), "L": (True, False)},
    )
    d, cap, tr = _driver(lister=lambda: [
        Device(id="IRON", platform="ios", name="设备 A", state="ready"),
        Device(id="L", platform="ios", name="L", state="ready"),
    ])
    comp = CompositeDriver([wda, d])
    devs = comp.list_devices()
    by = {x.id: x for x in devs}
    assert len(devs) == 2 and by["IRON"].state == "locked" and by["L"].state == "ready"
    assert comp.device_flags("L") == (False, False)
    # 设备 A 走 WDA；设备 B 走 CoreDevice
    comp.screenshot("IRON")
    assert wda._calls[-1] == ("screenshot", "IRON")
    comp.screenshot("L")
    assert cap.qualities == [90]


def test_composite_explicit_hid_overrides_coredevice_fallback():
    explicit = _WdaStub(
        [Device(id="L", platform="ios", name="L", state="ready")],
        {"L": (False, False)},
    )
    d, _, _ = _driver(lister=lambda: [Device(id="L", platform="ios", name="L", state="ready")])
    comp = CompositeDriver([explicit, d])
    devs = comp.list_devices()
    assert len(devs) == 1 and comp._route["L"] is explicit
