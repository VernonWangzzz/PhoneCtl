"""tests/test_hid_calibration.py — HID 坐标校准与持久化。"""
from __future__ import annotations

import json
import stat

import pytest

from phonectl.devices.drivers.base import DriverError
from phonectl.devices.hid_calibration import CalibrationStore, HidCalibration


def test_to_pixel_identity_and_clamp():
    cal = HidCalibration(screen_w=1170, screen_h=2532)
    assert cal.to_pixel(0.5, 0.5) == (585, 1266)
    assert cal.to_pixel(0, 0) == (0, 0)
    assert cal.to_pixel(1, 1) == (1169, 2531)
    # 越界归一化值夹取
    assert cal.to_pixel(-1, 2) == (0, 2531)


def test_to_pixel_scale_offset():
    cal = HidCalibration(screen_w=1000, screen_h=2000, offset_x=10, offset_y=-5,
                         scale_x=0.9, scale_y=1.1)
    assert cal.to_pixel(0.5, 0.5) == (round(10 + 0.5 * 1000 * 0.9),
                                     round(-5 + 0.5 * 2000 * 1.1))
    # 夹取到屏幕范围
    assert cal.to_pixel(1, 1)[1] == 1999


def test_validation_errors():
    with pytest.raises(DriverError):
        HidCalibration(screen_w=0, screen_h=100)
    with pytest.raises(DriverError):
        HidCalibration(screen_w=100, screen_h=100, scale_x=0)
    with pytest.raises(DriverError):
        HidCalibration(screen_w=100, screen_h=100, offset_x=float("nan"))
    with pytest.raises(DriverError):
        HidCalibration(screen_w=100, screen_h=100, click_settle_ms=-1)


def test_store_roundtrip_and_permissions(tmp_path):
    store = CalibrationStore(tmp_path / "hid")
    assert store.load("UDID-L") is None
    with pytest.raises(DriverError, match="hid calib"):
        store.get_or_raise("UDID-L")
    cal = HidCalibration(screen_w=1170, screen_h=2532, offset_x=1.5, scale_x=0.99,
                         pointer_settle_ms=80, click_settle_ms=30)
    p = store.save("UDID-L", cal)
    assert p.name == "UDID-L.json"
    assert stat.S_IMODE(p.stat().st_mode) == 0o600
    loaded = store.load("UDID-L")
    assert loaded == cal
    assert loaded is not None and loaded.to_pixel(0.5, 0.5) == cal.to_pixel(0.5, 0.5)
    assert store.delete("UDID-L") is True
    assert store.delete("UDID-L") is False


def test_store_rejects_bad_udid_and_corrupt_file(tmp_path):
    store = CalibrationStore(tmp_path / "hid")
    with pytest.raises(DriverError):
        store.save("..", HidCalibration(screen_w=10, screen_h=10))
    (tmp_path / "hid").mkdir(parents=True, exist_ok=True)
    (tmp_path / "hid" / "bad.json").write_text(json.dumps({"screen_w": "x"}), encoding="utf-8")
    with pytest.raises(DriverError, match="损坏"):
        store.load("bad")


def test_store_ignores_unknown_fields(tmp_path):
    store = CalibrationStore(tmp_path / "hid")
    (tmp_path / "hid").mkdir(parents=True, exist_ok=True)
    (tmp_path / "hid" / "u.json").write_text(json.dumps({
        "screen_w": 720, "screen_h": 1280, "future_field": 1}), encoding="utf-8")
    cal = store.load("u")
    assert cal is not None and cal.screen_w == 720 and cal.screen_h == 1280
