from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("wireless_activator", ROOT / "tools" / "activator" / "wireless.py")
assert SPEC and SPEC.loader
mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mod)


class FakeAdb:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[tuple] = []

    def __call__(self, *args, timeout=20.0):
        self.calls.append(tuple(args))
        if not self.responses:
            return 0, ""
        r = self.responses.pop(0)
        if callable(r):
            return r(args)
        return r


def test_parse_devices_and_ip_regex():
    devs = mod.parse_devices(
        "List of devices attached\nR5CX00FAKE01\tdevice\n192.168.1.23:5555\tdevice\n10.0.0.2:5555\toffline\n")
    assert devs == [
        {"serial": "R5CX00FAKE01", "state": "device"},
        {"serial": "192.168.1.23:5555", "state": "device"},
        {"serial": "10.0.0.2:5555", "state": "offline"},
    ]
    assert mod.IP_RE.search("    inet 192.168.1.23/22 brd 192.168.1.255").group(1) == "192.168.1.23"


def test_enable_sequence_calls_tcpip_connect_and_verifies(monkeypatch):
    fake = FakeAdb([
        (0, "    inet 192.168.1.23/22 brd 192.168.1.255"),  # ip addr
        (0, "restarting in TCP mode port: 5555"),            # tcpip
        (0, "connected to 192.168.1.23:5555"),              # connect
        (0, "List of devices attached\n192.168.1.23:5555\tdevice\n"),
    ])
    monkeypatch.setattr(mod, "adb", fake)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    res = mod.enable("R5CX00FAKE01", 5555, 0.1)
    assert res["wireless"] == "192.168.1.23:5555" and res["connected"] is True
    assert fake.calls[1] == ("-s", "R5CX00FAKE01", "tcpip", "5555")
    assert fake.calls[2] == ("connect", "192.168.1.23:5555")


def test_enable_fails_when_no_wifi_ip(monkeypatch):
    fake = FakeAdb([(0, ""), (0, "")])
    monkeypatch.setattr(mod, "adb", fake)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    try:
        mod.enable("R5CX00FAKE01")
        raise AssertionError("should fail")
    except SystemExit as exc:
        assert "wlan0" in str(exc)


def test_disable_with_usb_restore_and_pair(monkeypatch):
    fake = FakeAdb([
        (0, "List of devices attached\nR5CX00FAKE01\tdevice\n192.168.1.23:5555\tdevice\n"),  # list
        (0, "restarting in USB mode"),   # adb -s wireless usb
        (0, "disconnected 192.168.1.23:5555"),  # disconnect
        (0, "Successfully paired to 192.168.1.23:37000 [guid=adb-xxx]"),
    ])
    monkeypatch.setattr(mod, "adb", fake)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    res = mod.disable(restore_usb=True)
    assert res["disconnected"] == ["192.168.1.23:5555"] and res["restore_usb"] is True
    assert fake.calls[1] == ("-s", "192.168.1.23:5555", "usb")
    assert fake.calls[2] == ("disconnect", "192.168.1.23:5555")
    pr = mod.pair("192.168.1.23:37000", "123456")
    assert pr["ok"] is True
    assert fake.calls[-1] == ("pair", "192.168.1.23:37000", "123456")


def test_enable_prints_auth_hint_when_connect_unauthorized(monkeypatch):
    fake = FakeAdb([
        (0, "    inet 192.168.1.23/22 brd 192.168.1.255"),
        (0, "restarting in TCP mode port: 5555"),
        (0, "failed to authenticate to 192.168.1.23:5555"),
    ])
    monkeypatch.setattr(mod, "adb", fake)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    try:
        mod.enable("R5CX00FAKE01")
        raise AssertionError("should fail")
    except SystemExit as exc:
        msg = str(exc)
        assert "failed to authenticate" in msg
        assert "允许 USB 调试" in msg and "pair" in msg
