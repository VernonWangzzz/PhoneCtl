"""tests/test_hid_doctor.py — hid doctor 检查项与 CLI 交互校准。"""
from __future__ import annotations

import json

import pytest

import phonectl.devices.hid_transport as ht
from phonectl.cli import main as cli_main
from phonectl.config import Config
from phonectl.devices.drivers.base import DriverError
from phonectl.devices.hid_calibration import CalibrationStore, HidCalibration
from phonectl.devices.hid_doctor import run_doctor

JPEG = b"\xff\xd8\xff\xe0fake\xff\xd9"


class FakeTr:
    def __init__(self, res=None):
        self.res = res if res is not None else {
            "ok": True, "firmware": "esp32-hid", "version": "0.1", "mode": "ble",
            "pointer": "relative", "connected": True}
        self.closed = 0

    def call(self, cmd, timeout=None):
        assert cmd["cmd"] == "status"
        return self.res

    def close(self):
        self.closed += 1


def _cfg(tmp_path):
    state = tmp_path / "wda-state"
    state.mkdir()
    (state / "config.json").write_text(json.dumps({"udid": "WDA-UDID"}))
    return Config(data_root=tmp_path / "data", templates_dir=tmp_path, profiles_dir=tmp_path,
                  iphone_use_state=state)


def _raw(**extra):
    e = {"UDID-L": {"name": "TestPhoneB", "port": "/dev/fake", "capture": {"kind": "static"}}}
    e["UDID-L"].update(extra)
    return json.dumps(e)


def test_doctor_all_good(tmp_path):
    cfg = _cfg(tmp_path)
    store = CalibrationStore(tmp_path / "data" / "hid")
    store.save("UDID-L", HidCalibration(screen_w=1170, screen_h=2532))
    trs = []
    rep = run_doctor(cfg, raw=_raw(), transport_factory=lambda e: (trs.append(FakeTr()) or trs[-1]),
                     capture_probe=lambda e, d: (True, "bytes=123"), calibration_store=store)
    assert rep["ok"] is True and rep["summary"] == "1/1 台设备检查通过"
    checks = {c["name"]: c for c in rep["devices"][0]["checks"]}
    assert checks["wda_conflict"]["ok"] and checks["control"]["ok"]
    assert checks["transport"]["ok"] and "mode=ble" in checks["transport"]["detail"]
    assert checks["calibration"]["ok"] and checks["capture"]["ok"]
    assert trs[0].closed == 1


def test_doctor_reports_failures_and_suggestions(tmp_path):
    cfg = _cfg(tmp_path)
    # WDA 冲突 + disconnected + 无校准 + 采集失败
    raw = json.dumps({"WDA-UDID": {"port": "/dev/fake"}})
    tr = FakeTr({"ok": True, "connected": False, "mode": "ble", "pointer": "relative"})
    rep = run_doctor(cfg, raw=raw, transport_factory=lambda e: tr,
                     capture_probe=lambda e, d: (False, "CaptureError: no signal"))
    assert rep["ok"] is False
    chk = {c["name"]: c for c in rep["devices"][0]["checks"]}
    assert chk["wda_conflict"]["ok"] is False
    assert chk["connected"]["ok"] is False
    assert chk["calibration"]["ok"] is False
    assert chk["capture"]["ok"] is False
    assert len(rep["devices"][0]["suggestions"]) >= 3


def test_doctor_coredevice_skeleton_and_filter(tmp_path):
    cfg = _cfg(tmp_path)
    raw = json.dumps({"C": {"control": "coredevice"}})
    rep = run_doctor(cfg, raw=raw, transport_factory=lambda e: None,
                     capture_probe=lambda e, d: (True, "ok"))
    chk = {c["name"]: c for c in rep["devices"][0]["checks"]}
    assert chk["control"]["ok"] is True and "experimental" in chk["control"]["detail"]
    assert rep["ok"] is False  # transport/capture 检查仍失败
    assert any("type_text" in s or "ble" in s.lower() for s in rep["devices"][0]["suggestions"])
    assert run_doctor(cfg, raw=raw, device_id="NOPE")["ok"] is False
    assert run_doctor(cfg, raw="")["ok"] is False
    assert run_doctor(cfg, raw="{bad")["ok"] is False


def test_doctor_transport_exception(tmp_path):
    cfg = _cfg(tmp_path)
    def boom(e):
        raise RuntimeError("no serial")
    rep = run_doctor(cfg, raw=_raw(), transport_factory=boom,
                     capture_probe=lambda e, d: (True, "ok"))
    chk = {c["name"]: c for c in rep["devices"][0]["checks"]}
    assert chk["transport"]["ok"] is False and "no serial" in chk["transport"]["detail"]


def test_cli_calib_samples_and_interactive(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PHONECTL_DATA", str(tmp_path / "data"))
    sf = tmp_path / "samples.json"
    sf.write_text(json.dumps([[0.2, 0.2, 0.26, 0.26], [0.5, 0.5, 0.5, 0.5], [0.8, 0.8, 0.74, 0.74]]))
    rc = cli_main(["hid", "calib", "--device", "U", "--samples", str(sf),
                   "--screen-w", "1000", "--screen-h", "2000", "--click-settle-ms", "15", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and out["ok"] is True
    c = out["calibration"]
    assert c["scale_x"] == pytest.approx(0.8, abs=1e-6)
    assert c["offset_x"] == pytest.approx(100.0, abs=1e-6)
    assert c["click_settle_ms"] == 15
    # interactive
    _it = iter(["0.2,0.2,0.26,0.26", "0.8,0.8,0.74,0.74", ""])
    monkeypatch.setattr("builtins.input", lambda: next(_it))
    rc2 = cli_main(["hid", "calib", "--device", "U2", "--interactive",
                    "--screen-w", "1000", "--screen-h", "2000", "--json"])
    out2 = json.loads(capsys.readouterr().out)
    assert rc2 == 0 and out2["calibration"]["scale_x"] == pytest.approx(0.8, abs=1e-6)
    # 坏 samples rc2
    sf.write_text(json.dumps([1, 2]))
    rc3 = cli_main(["hid", "calib", "--device", "U3", "--samples", str(sf)])
    assert rc3 == 2
    capsys.readouterr()


def test_cli_hid_doctor_json(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PHONECTL_DATA", str(tmp_path / "data"))
    monkeypatch.setattr(ht, "SerialHidTransport", lambda port, *a, **kw: FakeTr())
    monkeypatch.setenv("PHONECTL_HID_DEVICES", json.dumps({
        "UDID-L": {"port": "/dev/fake", "capture": {"kind": "static",
                                                   "frame_b64": "data"}}}))
    # static frame_b64 'data' 不是合法 JPEG → capture 失败；但 doctor 输出应可解析
    rc = cli_main(["hid", "doctor", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert out["devices"][0]["id"] == "UDID-L"
    assert any(c["name"] == "capture" and not c["ok"] for c in out["devices"][0]["checks"])
    assert rc == 1
