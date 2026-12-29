"""tests/test_hid_server.py — HID 驱动接入控制面/设备墙与 CompositeDriver 按设备 repair。"""
from __future__ import annotations

import base64
import json

from fastapi.testclient import TestClient

from phonectl.config import Config
from phonectl.devices.capture import StaticCapture
from phonectl.devices.drivers.composite import CompositeDriver
from phonectl.devices.drivers.hid import HidDriver
from phonectl.devices.hid_calibration import CalibrationStore, HidCalibration
from phonectl.devices.pool import DevicePool
from phonectl.models import Device
from phonectl.server.app import create_app
from phonectl.service import AppState

JPEG = b"\xff\xd8\xff\xe0fake-hid-frame\xff\xd9"
H = {"X-PhoneCtl-Token": "tok"}


class FakeTransport:
    def __init__(self):
        self.calls = []
        self.closed = 0
        self.connected = 0

    def call(self, cmd, timeout=None):
        self.calls.append(dict(cmd))
        return {"ok": True, "firmware": "fake"}

    def close(self):
        self.closed += 1

    def connect(self):
        self.connected += 1


def _make_state(tmp_path):
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path,
                 iphone_use_state=tmp_path / "iphone-state")
    store = CalibrationStore(tmp_path / "hid")
    store.save("UDID-L", HidCalibration(screen_w=1000, screen_h=2000))
    tr = FakeTransport()
    cap = StaticCapture(JPEG)
    drv = HidDriver(cfg, transports={"UDID-L": tr}, captures={"UDID-L": cap}, calibration_store=store)
    drv.register_device("UDID-L", transport=tr, capture=cap, name="TestPhoneB")
    comp = CompositeDriver([drv])
    state = AppState(cfg, pool=DevicePool([comp]))
    return state, drv, tr, cap


def test_hid_device_in_devices_screenshot_stream_repair(tmp_path):
    state, drv, tr, cap = _make_state(tmp_path)
    app = create_app(state, token="tok")
    with TestClient(app) as c:
        devs = c.get("/devices", headers=H).json()
        assert len(devs) == 1
        row = devs[0]
        assert row["id"] == "UDID-L" and row["meta"]["hid"] is True and row["meta"]["tree"] is False
        # screenshot
        r = c.get("/devices/UDID-L/screenshot", headers=H)
        assert r.status_code == 200 and r.content == JPEG and r.headers["content-type"].startswith("image/jpeg")
        # MJPEG stream first frame
        with c.stream("GET", "/devices/UDID-L/stream", headers=H) as s:
            assert s.status_code == 200
            chunk = b""
            for part in s.iter_bytes():
                chunk += part
                if b"\xff\xd9" in chunk:
                    break
            assert b"--frame" in chunk and JPEG[:4] in chunk
        # repair routes to HidDriver with device_id (CompositeDriver 委托)
        rr = c.post("/devices/UDID-L/repair", headers=H)
        assert rr.status_code == 200 and rr.json()["ok"] is True
        assert tr.closed >= 1 and tr.connected >= 1
        assert tr.calls[-1]["cmd"] == "status"


def test_composite_repair_passes_device_id_and_falls_back(tmp_path):
    calls = []

    class PerDevice:
        def __init__(self, did):
            self.did = did

        def list_devices(self):
            return [Device(id=self.did, platform="ios", state="ready")]

        def repair(self, rebuild=False, device_id=""):
            calls.append((self.did, rebuild, device_id))
            return True

    comp = CompositeDriver([PerDevice("A"), PerDevice("B")])
    assert comp.repair(device_id="B") is True
    assert calls == [("B", False, "B")]  # 不会去修 A


def test_default_drivers_appends_hid_when_env_set(tmp_path, monkeypatch):
    import phonectl.devices.factory as f
    import phonectl.devices.hid_factory as hf

    class FT(FakeTransport):
        def __init__(self, port):
            super().__init__()
            self.port = port

    monkeypatch.setattr(hf, "_default_transport", lambda port: FT(port))
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path,
                 iphone_use_state=tmp_path / "state")
    # 不设 env：无 HidDriver
    monkeypatch.delenv("PHONECTL_HID_DEVICES", raising=False)
    assert not any(type(d).__name__ == "HidDriver" for d in f.default_drivers(cfg))
    monkeypatch.setenv("PHONECTL_HID_DEVICES", json.dumps({
        "UDID-L": {"port": "/dev/fake", "capture": {"kind": "static",
                                                   "frame_b64": base64.b64encode(JPEG).decode()}}}))
    drivers = f.default_drivers(cfg)
    hid = [d for d in drivers if type(d).__name__ == "HidDriver"]
    assert len(hid) == 1
    assert [d.id for d in hid[0].list_devices()] == ["UDID-L"]
