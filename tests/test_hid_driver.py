"""tests/test_hid_driver.py — HidDriver 协议、采集、校准与错误路径。"""
from __future__ import annotations

import pytest

from phonectl.config import Config
from phonectl.devices.capture import CaptureError, StaticCapture
from phonectl.devices.drivers.base import DriverError
from phonectl.devices.drivers.hid import HidDriver
from phonectl.devices.hid_calibration import CalibrationStore, HidCalibration

JPEG = b"\xff\xd8\xff\xe0fake-jpeg\xff\xd9"
PNG = b"\x89PNG\r\n\x1a\nfake-png"


class FakeTransport:
    def __init__(self, responses=None, default=None):
        self.responses = list(responses or [])
        self.default = {"ok": True} if default is None else default
        self.calls = []
        self.closed = 0
        self.connected = 0
        self.connect_error = None

    def call(self, cmd, timeout=None):
        self.calls.append(dict(cmd))
        if self.responses:
            return self.responses.pop(0)
        return dict(self.default)

    def close(self):
        self.closed += 1

    def connect(self):
        self.connected += 1
        if self.connect_error:
            raise self.connect_error


class QualityCapture(StaticCapture):
    def __init__(self, frame=JPEG):
        super().__init__(frame)
        self.qualities = []

    def frame_jpeg(self, quality=60):
        self.qualities.append(quality)
        return super().frame_jpeg(quality)


def _driver(tmp_path, *, transport=None, capture=None, cal=None, udid="UDID-L"):
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path)
    store = CalibrationStore(tmp_path / "hid")
    store.save(udid, cal or HidCalibration(screen_w=1000, screen_h=2000))
    tr = transport or FakeTransport()
    cap = capture or QualityCapture()
    d = HidDriver(cfg, transports={udid: tr}, captures={udid: cap}, calibration_store=store,
                  ocr_fn=lambda shot: "设置\n关于本机")
    d.register_device(udid, transport=tr, capture=cap, name="TestPhoneB",
                      meta={"hid_size": [1000, 2000]})
    return d, tr, cap, store


def test_devices_and_capabilities(tmp_path):
    d, _, _, _ = _driver(tmp_path)
    devs = d.list_devices()
    assert len(devs) == 1 and devs[0].id == "UDID-L" and devs[0].name == "TestPhoneB"
    assert devs[0].meta["hid"] is True and devs[0].meta["tree"] is False
    assert d.has_tree is False


def test_screenshot_and_observe(tmp_path):
    d, _, cap, _ = _driver(tmp_path)
    shot = d.screenshot("UDID-L")
    assert shot == JPEG and cap.qualities == [90]
    jpeg = d.screenshot_jpeg("UDID-L", quality=55)
    assert jpeg == JPEG and cap.qualities == [90, 55]
    obs = d.observe("UDID-L")
    assert obs.device_id == "UDID-L" and obs.nodes == []
    assert obs.screen_text == "设置\n关于本机"
    assert (obs.width, obs.height) == (1000, 2000)


def test_screenshot_accepts_png_and_rejects_garbage(tmp_path):
    d, _, cap, _ = _driver(tmp_path, capture=QualityCapture(PNG))
    assert d.screenshot("UDID-L") == PNG
    d2, _, _, _ = _driver(tmp_path / "x", capture=QualityCapture(b"not-an-image"))
    with pytest.raises(DriverError, match="HID 截图失败"):
        d2.screenshot("UDID-L")
    assert d2.device_flags("UDID-L") == (True, False)


def test_screenshot_capture_error_sets_flag_and_repair_clears(tmp_path):
    cap = QualityCapture()
    cap.fail = "采集卡断开"
    d, tr, _, _ = _driver(tmp_path, capture=cap)
    with pytest.raises(DriverError, match="HID 截图失败"):
        d.screenshot("UDID-L")
    assert d.device_flags("UDID-L") == (True, False)
    assert d.needs_repair is True
    assert d.repair(device_id="UDID-L") is True
    assert d.device_flags("UDID-L") == (False, False) and d.needs_repair is False


def test_tap_swipe_use_calibrated_pixel_coords(tmp_path):
    cal = HidCalibration(screen_w=1000, screen_h=2000, offset_x=10, scale_x=0.9)
    d, tr, _, _ = _driver(tmp_path, cal=cal)
    d.tap("UDID-L", 0.5, 0.5)
    assert tr.calls[-1] == {"cmd": "tap", "x": round(10 + 0.5 * 1000 * 0.9),
                            "y": 1000, "ms": 0}
    d.tap("UDID-L", 100, 200, norm=False)
    assert tr.calls[-1] == {"cmd": "tap", "x": 100, "y": 200, "ms": 0}
    d.swipe("UDID-L", 0.1, 0.2, 0.8, 0.9, 250)
    assert tr.calls[-1]["cmd"] == "swipe" and tr.calls[-1]["ms"] == 250
    with pytest.raises(DriverError, match="越界"):
        d.tap("UDID-L", 5000, 5000, norm=False)


def test_type_text_ascii_and_non_ascii(tmp_path):
    d, tr, _, _ = _driver(tmp_path)
    d.type_text("UDID-L", "hello 123")
    assert tr.calls[-1] == {"cmd": "text", "text": "hello 123"}
    d.type_text("UDID-L", "你好")
    assert tr.calls[-1]["cmd"] == "clipboard" and tr.calls[-1]["op"] == "paste"
    assert tr.calls[-1]["text"] == "你好"
    n = len(tr.calls)
    d.type_text("UDID-L", "")
    assert len(tr.calls) == n


def test_press_and_launch(tmp_path):
    d, tr, _, _ = _driver(tmp_path)
    d.press("UDID-L", "home")
    assert tr.calls[-1] == {"cmd": "key", "system": "home"}
    d.press("UDID-L", "back")
    assert tr.calls[-1]["cmd"] == "swipe" and tr.calls[-1]["x1"] == round(0.01 * 1000)
    d.press("UDID-L", "lock")
    assert tr.calls[-1] == {"cmd": "key", "system": "lock"}
    with pytest.raises(DriverError, match="未知按键"):
        d.press("UDID-L", "nope")
    with pytest.raises(DriverError, match="不支持按 bundle 启动"):
        d.launch("UDID-L", "com.apple.Preferences")


def test_transport_error_and_repair(tmp_path):
    tr = FakeTransport([{"ok": False, "error": "timeout"}], default={"ok": True})
    d, _, _, _ = _driver(tmp_path, transport=tr)
    with pytest.raises(DriverError, match="HID tap 失败: timeout"):
        d.tap("UDID-L", 0.5, 0.5)
    assert d.device_flags("UDID-L") == (True, False)
    assert d.repair(device_id="UDID-L") is True
    assert tr.closed >= 1 and tr.connected >= 1
    assert d.device_flags("UDID-L") == (False, False)


def test_unknown_device_and_missing_calibration(tmp_path):
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path)
    d = HidDriver(cfg, transports={}, captures={})
    with pytest.raises(DriverError, match="未配置设备"):
        d.tap("NOPE", 0.5, 0.5)
    store = CalibrationStore(tmp_path / "hid")
    tr = FakeTransport()
    cap = QualityCapture()
    d2 = HidDriver(cfg, transports={"U": tr}, captures={"U": cap}, calibration_store=store)
    with pytest.raises(DriverError, match="hid calib"):
        d2.tap("U", 0.5, 0.5)
    with pytest.raises(DriverError, match="没有画面采集源"):
        d.register_device("V", transport=tr, capture=QualityCapture())  # 先登记再删 capture
        d._captures.pop("V")
        d.screenshot("V")


def test_refresh_status_updates_meta_and_errors(tmp_path):
    class StatusTransport(FakeTransport):
        def __init__(self, res):
            super().__init__()
            self.res = res

        def status(self, timeout=None):
            return self.res

    tr = StatusTransport({"ok": True, "firmware": "esp32-hid", "version": "0.1",
                          "mode": "otg", "pointer": "absolute", "connected": True})
    d, _, _, _ = _driver(tmp_path, transport=tr)
    res = d.refresh_status("UDID-L")
    assert res["ok"] is True
    meta = d.list_devices()[0].meta
    assert meta["control"] == "otg" and meta["pointer"] == "absolute"
    assert meta["hid_status"]["firmware"] == "esp32-hid" and meta["hid_status"]["connected"] is True
    assert d.device_flags("UDID-L") == (False, False)

    bad = StatusTransport({"ok": False, "error": "ble_disconnected"})
    d2, _, _, _ = _driver(tmp_path, transport=bad)
    res2 = d2.refresh_status("UDID-L")
    assert res2["ok"] is False and d2.device_flags("UDID-L") == (True, False)
    # 恢复后清除错误
    bad.res = {"ok": True, "mode": "ble", "pointer": "relative", "connected": True}
    assert d2.refresh_status("UDID-L")["ok"] is True
    assert d2.device_flags("UDID-L") == (False, False)
