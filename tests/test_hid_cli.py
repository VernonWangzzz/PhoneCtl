"""tests/test_hid_cli.py — phonectl hid calib/status/test。"""
from __future__ import annotations

import base64
import json

import phonectl.devices.hid_factory as hf
import phonectl.devices.hid_transport as ht
from phonectl.cli import main as cli_main

JPEG = b"\xff\xd8\xff\xe0fake\xff\xd9"


class FakeSerialTransport:
    instances = []

    def __init__(self, port, *a, **kw):
        self.port = port
        self.calls = []
        self.closed = 0
        FakeSerialTransport.instances.append(self)

    def call(self, cmd, timeout=None):
        self.calls.append(dict(cmd))
        if cmd.get("cmd") == "status":
            return {"ok": True, "firmware": "fake", "version": "0.1"}
        return {"ok": True}

    def close(self):
        self.closed += 1

    def connect(self):
        pass


def test_cli_hid_calib_writes_file_and_validates(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PHONECTL_DATA", str(tmp_path / "data"))
    rc = cli_main(["hid", "calib", "--device", "UDID-L", "--screen-w", "1000", "--screen-h", "2000",
                   "--offset-x", "2", "--scale-y", "1.1", "--click-settle-ms", "20", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and out["ok"] is True
    p = tmp_path / "data" / "hid" / "UDID-L.json"
    assert p.is_file()
    saved = json.loads(p.read_text())
    assert saved["screen_w"] == 1000 and saved["offset_x"] == 2 and saved["click_settle_ms"] == 20
    # 非法参数 rc2
    rc2 = cli_main(["hid", "calib", "--device", "UDID-L", "--screen-w", "0"])
    assert rc2 == 2
    capsys.readouterr()


def test_cli_hid_status_reports_transport_and_calibration(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PHONECTL_DATA", str(tmp_path / "data"))
    monkeypatch.setattr(ht, "SerialHidTransport", FakeSerialTransport)
    FakeSerialTransport.instances.clear()
    monkeypatch.setenv("PHONECTL_HID_DEVICES", json.dumps({
        "UDID-L": {"name": "TestPhoneB", "port": "/dev/cu.fake"}}))
    rc = cli_main(["hid", "status", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and out["ok"] is True
    row = out["devices"][0]
    assert row["id"] == "UDID-L" and row["ok"] is True and row["status"]["firmware"] == "fake"
    assert row["calibrated"] is False
    # 未配置时提示并 rc0
    monkeypatch.delenv("PHONECTL_HID_DEVICES", raising=False)
    rc0 = cli_main(["hid", "status"])
    assert rc0 == 0 and "未配置" in capsys.readouterr().out
    # 非法 JSON rc2
    monkeypatch.setenv("PHONECTL_HID_DEVICES", "{bad")
    rc2 = cli_main(["hid", "status"])
    assert rc2 == 2
    capsys.readouterr()


def test_cli_hid_test_tap_and_shot(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PHONECTL_DATA", str(tmp_path / "data"))
    monkeypatch.setattr(ht, "SerialHidTransport", FakeSerialTransport)
    monkeypatch.setattr(hf, "_default_transport", lambda port: FakeSerialTransport(port))
    FakeSerialTransport.instances.clear()
    env = {"UDID-L": {"name": "L", "port": "/dev/cu.fake", "screen_w": 1000, "screen_h": 2000,
                      "capture": {"kind": "static", "frame_b64": base64.b64encode(JPEG).decode()}}}
    monkeypatch.setenv("PHONECTL_HID_DEVICES", json.dumps(env))
    shot = tmp_path / "shot.jpg"
    rc = cli_main(["hid", "test", "--device", "UDID-L", "--tap", "0.5,0.5", "--shot", str(shot), "--json"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and out["ok"] is True and shot.read_bytes() == JPEG
    steps = [s["step"] for s in out["steps"]]
    assert steps == ["status", "tap", "screenshot"]
    tr = FakeSerialTransport.instances[-1]
    assert tr.calls[-1] == {"cmd": "tap", "x": 500, "y": 1000, "ms": 0}
    # 未知设备 rc2
    rc2 = cli_main(["hid", "test", "--device", "NOPE"])
    assert rc2 == 2
    capsys.readouterr()
    # 坏 --tap rc2
    rc3 = cli_main(["hid", "test", "--device", "UDID-L", "--tap", "bad"])
    assert rc3 == 2
    capsys.readouterr()
