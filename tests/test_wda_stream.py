from __future__ import annotations

import pytest

from phonectl.config import Config
from phonectl.devices.drivers.base import DriverError
from phonectl.devices.drivers.wda import WdaDriver
from phonectl.devices.wda_stream import PRESETS, WdaMjpegStream, configure_wda_mjpeg
from tests.conftest import make_png


def test_consume_parses_split_frames(tmp_path):
    s = WdaMjpegStream("00008030-001A2B3C4D5E001E", tmp_path)
    f1 = b"\xff\xd8AAAA\xff\xd9"
    f2 = b"\xff\xd8BBBB\xff\xd9"
    s._consume(f1 + f2[:5])
    assert s.latest == f1 and s.seq == 1
    s._consume(f2[5:])
    assert s.latest == f2 and s.seq == 2
    assert s.fresh() == f2
    assert s.snapshot()["bytes"] == len(f2)
    assert s.snapshot()["error"] is None


def test_fresh_expires_when_stale(tmp_path):
    s = WdaMjpegStream("u", tmp_path)
    s._consume(b"\xff\xd8X\xff\xd9")
    assert s.fresh() is not None
    s.ts -= 10
    assert s.fresh() is None


def test_presets_match_iosctl():
    assert PRESETS["fast"] == {"mjpegServerFramerate": 30, "mjpegScalingFactor": 35,
                               "mjpegServerScreenshotQuality": 15}
    assert PRESETS["turbo"]["mjpegScalingFactor"] == 25
    assert PRESETS["sharp"]["mjpegServerFramerate"] == 12


def test_configure_wda_mjpeg_posts_settings(monkeypatch):
    import httpx

    class Resp:
        def __init__(self, data, status=200):
            self._d = data
            self.status_code = status

        def json(self):
            return self._d

    calls: dict = {}

    def fake_get(url, timeout=8):
        calls["get"] = url
        return Resp({"value": {"error": "unknown command"}, "sessionId": "ABCDEFGHIJ-KLM"})

    def fake_post(url, json=None, timeout=8):
        calls["post"] = (url, json)
        return Resp({})

    monkeypatch.setattr(httpx, "get", fake_get)
    monkeypatch.setattr(httpx, "post", fake_post)
    assert configure_wda_mjpeg(18110, "fast") is True
    assert calls["get"] == "http://127.0.0.1:18110/sessions"
    assert calls["post"][0] == "http://127.0.0.1:18110/session/ABCDEFGHIJ-KLM/appium/settings"
    assert calls["post"][1]["settings"]["mjpegScalingFactor"] == 35
    assert configure_wda_mjpeg(18110, "nope") is False


def test_wda_screenshot_jpeg_prefers_fresh_frame_then_falls_back(tmp_path, monkeypatch):
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path)
    d = WdaDriver(cfg)

    class MJ:
        def __init__(self, frame):
            self.frame = frame

        def fresh(self):
            return self.frame

    monkeypatch.setattr(d, "_ensure_mjpeg", lambda device_id: MJ(b"\xff\xd8FAST\xff\xd9"))
    assert d.screenshot_jpeg("x") == b"\xff\xd8FAST\xff\xd9"

    monkeypatch.setattr(d, "_ensure_mjpeg", lambda device_id: MJ(None))
    monkeypatch.setattr(d, "screenshot", lambda device_id: make_png(10, 10))
    out = d.screenshot_jpeg("x")
    assert out[:2] == b"\xff\xd8"

    def boom(device_id):
        raise DriverError("iPhone 已锁屏")

    monkeypatch.setattr(d, "screenshot", boom)
    with pytest.raises(DriverError):
        d.screenshot_jpeg("x")


def test_reset_mjpeg_closes_and_reconfigures(tmp_path):
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path)
    d = WdaDriver(cfg)
    closed = []

    class MJ:
        def close(self):
            closed.append(True)

    d._mjpeg = MJ()
    d._mjpeg_configured = True
    d._reset_mjpeg()
    assert d._mjpeg is None and d._mjpeg_configured is False and closed == [True]


def test_wda_local_port_prefers_config_then_env(tmp_path, monkeypatch):
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path,
                 iphone_use_state=tmp_path)
    (tmp_path / "config.json").write_text('{"local_port": 19000}')
    d = WdaDriver(cfg)
    monkeypatch.delenv("PHONECTL_WDA_PORT", raising=False)
    assert d._wda_local_port() == 19000
    monkeypatch.setenv("PHONECTL_WDA_PORT", "19999")
    assert d._wda_local_port() == 19999
