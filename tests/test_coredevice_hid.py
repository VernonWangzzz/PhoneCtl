"""tests/test_coredevice_hid.py — CoreDevice HID 传输适配器骨架（FakeBackend，无需硬件）。"""
from __future__ import annotations

import json

import pytest

from phonectl.devices.coredevice_hid import CoreDeviceHidError, CoreDeviceHidTransport


class FakeBackend:
    def __init__(self, fail_open=False, info=None):
        self.fail_open = fail_open
        self.info = info or {"ios_version": "27.3", "version": "1.0"}
        self.calls = []
        self.opened = 0
        self.closed = 0
        self.paste_fn = None

    def open(self):
        self.opened += 1
        if self.fail_open:
            raise CoreDeviceHidError("tunnel_failed: device not trusted")

    def close(self):
        self.closed += 1

    def status_info(self):
        return dict(self.info)

    def tap(self, x, y):
        self.calls.append(("tap", x, y))

    def swipe(self, x1, y1, x2, y2, ms):
        self.calls.append(("swipe", x1, y1, x2, y2, ms))

    def touch(self, action, x, y):
        self.calls.append(("touch", action, x, y))

    def press(self, key):
        self.calls.append(("press", key))

    def type_text(self, text):
        self.calls.append(("type_text", text))


def test_status_and_command_mapping():
    b = FakeBackend()
    t = CoreDeviceHidTransport("UDID-IRON", backend=b)
    st = t.status()
    assert st["ok"] is True and st["mode"] == "coredevice" and st["pointer"] == "absolute"
    assert st["connected"] is True and st["ios_version"] == "27.3" and st["experimental"] is True
    assert b.opened == 1
    assert t.call({"cmd": "config", "screen_w": 1000, "screen_h": 2000}) == {"ok": True}
    assert t.call({"cmd": "tap", "x": 10, "y": 20}) == {"ok": True}
    assert b.calls[-1] == ("tap", 10, 20)
    assert t.call({"cmd": "swipe", "x1": 1, "y1": 2, "x2": 3, "y2": 4, "ms": 150}) == {"ok": True}
    assert b.calls[-1] == ("swipe", 1, 2, 3, 4, 150)
    assert t.call({"cmd": "touch", "action": "down", "x": 5, "y": 6}) == {"ok": True}
    assert b.calls[-1] == ("touch", "down", 5, 6)
    assert t.call({"cmd": "touch", "action": "up", "x": 5, "y": 6}) == {"ok": True}
    assert t.call({"cmd": "touch", "action": "wat"})["ok"] is False
    assert t.call({"cmd": "key", "system": "home"}) == {"ok": True}
    assert b.calls[-1] == ("press", "home")
    assert t.call({"cmd": "key", "mods": ["gui"], "code": "v"})["ok"] is False
    assert t.call({"cmd": "text", "text": "hello"}) == {"ok": True}
    assert b.calls[-1] == ("type_text", "hello")
    assert t.call({"cmd": "wat"})["ok"] is False
    # clipboard 不支持时明确报错
    r = t.call({"cmd": "clipboard", "op": "paste", "text": "你好"})
    assert r["ok"] is False and "clipboard_unsupported" in r["error"]


def test_clipboard_when_backend_supports_paste():
    class B(FakeBackend):
        def paste_text(self, text):
            self.calls.append(("paste", text))

    b = B()
    t = CoreDeviceHidTransport("U", backend=b)
    assert t.call({"cmd": "clipboard", "op": "paste", "text": "你好"}) == {"ok": True}
    assert b.calls[-1] == ("paste", "你好")


def test_session_stop_close_and_error_paths():
    b = FakeBackend(fail_open=True)
    t = CoreDeviceHidTransport("U", backend=b)
    st = t.status()
    assert st["ok"] is False and "tunnel_failed" in st["error"]
    assert t.call({"cmd": "tap", "x": 1, "y": 2})["ok"] is False
    assert t.call({"cmd": "session", "op": "stop"}) == {"ok": True}
    # 正常 session stop 关闭 backend
    b2 = FakeBackend()
    t2 = CoreDeviceHidTransport("U2", backend=b2)
    t2.status()
    assert t2.call({"cmd": "session", "op": "stop"}) == {"ok": True}
    assert b2.closed >= 1 and t2.status()["ok"] is True  # 重新 open


def test_default_backend_reports_error_for_missing_device():
    # UDID 不在 USB 上：默认 backend 调 pymobiledevice3 会返回明确错误（不崩溃）
    t = CoreDeviceHidTransport("NO-SUCH-UDID-000")
    st = t.status()
    assert st["ok"] is False
    assert ("missing_dependency" in st["error"] or "coredevice_error" in st["error"]
            or "coredevice_" in st["error"])
    r = t.call({"cmd": "tap", "x": 0, "y": 0})
    assert r["ok"] is False


class FakeCliRunner:
    def __init__(self, info=None, fail=False):
        self.calls = []
        self.info = info
        self.fail = fail

    def __call__(self, args, timeout):
        self.calls.append(list(args))
        if self.fail:
            raise RuntimeError("coredevice_error(1): boom")
        if args[:2] == ["usbmux", "list"]:
            return '[{"UniqueDeviceID": "UDID-IRON", "ProductVersion": "27.3"}]'
        if args[:3] == ["developer", "core-device", "get-device-info"]:
            return self.info or json.dumps({"displayInfo": {"displays": [
                {"bounds": [[0.0, 0.0], [1206.0, 2622.0]]}]}})
        return ""

    def calls_of(self, prefix):
        return [c for c in self.calls if c[:len(prefix)] == prefix]


def test_default_backend_cli_command_mapping():
    from phonectl.devices.coredevice_hid import _DefaultPymobileBackend

    run = FakeCliRunner()
    b = _DefaultPymobileBackend("UDID-IRON", {"screen_w": 1170, "screen_h": 2532}, runner=run)
    info = b.status_info()
    assert info["screen"] == [1206, 2622] and info["ios_version"] == "27.3"
    b.tap(603, 1311)  # 603/1206=0.5, 1311/2622=0.5
    call = run.calls_of(["developer", "core-device", "hid", "tap"])[-1]
    assert call[4] == "0.500000" and call[5] == "0.500000"
    b.swipe(0, 0, 1206, 2622, 500)
    drag = run.calls_of(["developer", "core-device", "hid", "drag"])[-1]
    assert drag[4:8] == ["0.000000", "0.000000", "1.000000", "1.000000"]
    assert "--duration" in drag and drag[drag.index("--duration") + 1] == "0.500"
    b.press("volumeup")
    btn = run.calls_of(["developer", "core-device", "hid", "button"])[-1]
    assert btn[4] == "volume-up"
    b.type_text("hello")
    typ = run.calls_of(["developer", "core-device", "universal-hid-service", "type"])[-1]
    assert typ[-1] == "hello"
    with pytest.raises(CoreDeviceHidError):
        b.press("wat")
    with pytest.raises(CoreDeviceHidError):
        b.touch("down", 1, 2)


def test_default_backend_type_text_gate_ios26():
    from phonectl.devices.coredevice_hid import _DefaultPymobileBackend

    calls = []

    def runner(args, timeout):
        calls.append(list(args))
        if args[:2] == ["usbmux", "list"]:
            return '[{"UniqueDeviceID": "UDID-L", "ProductVersion": "26.2.1"}]'
        if args[:3] == ["developer", "core-device", "get-device-info"]:
            return json.dumps({"displayInfo": {"displays": [{"bounds": [[0.0, 0.0], [1170.0, 2532.0]]}]}})
        return ""

    b = _DefaultPymobileBackend("UDID-L", runner=runner)
    assert b.status_info()["ios_version"] == "26.2.1"
    with pytest.raises(CoreDeviceHidError, match="iOS 27"):
        b.type_text("abc")
    assert not any(c[:4] == ["developer", "core-device", "universal-hid-service", "type"] for c in calls)
