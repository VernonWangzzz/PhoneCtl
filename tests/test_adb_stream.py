from __future__ import annotations

import struct

from phonectl.config import Config
from phonectl.devices.adb_stream import AdbMjpegStream
from phonectl.devices.drivers.adb import AdbDriver
from phonectl.devices.wda_stream import extract_jpeg_frames


def test_extract_jpeg_frames_split():
    f1, f2 = b"\xff\xd8AAA\xff\xd9", b"\xff\xd8BBB\xff\xd9"
    frames, rest = extract_jpeg_frames(b"", f1 + f2[:4])
    assert frames == [f1] and rest == f2[:4]
    frames, rest = extract_jpeg_frames(rest, f2[4:])
    assert frames == [f2] and rest == b""


def test_adb_stream_consume_and_no_expiry():
    s = AdbMjpegStream("R5CX00FAKE01")
    s._consume(b"\xff\xd8X\xff\xd9")
    assert s.latest == b"\xff\xd8X\xff\xd9" and s.seq == 1
    s.ts -= 1000  # 静态画面旧帧仍有效（Android 流只在变化时出帧）
    assert s.fresh() == b"\xff\xd8X\xff\xd9"
    assert s.snapshot()["bytes"] == len(s.latest) == 5


def test_adb_stream_defaults():
    s = AdbMjpegStream("R5CX00FAKE01", fps=15)
    assert s.size == "540x1170" and s.bit_rate == 4_000_000 and s.fps == 15
    assert s.time_limit == 170


def _driver(tmp_path):
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path)
    return AdbDriver(cfg)


def test_driver_stream_size_even(tmp_path):
    d = _driver(tmp_path)
    d.screen_size = lambda device_id: (1080, 2340)
    assert d._stream_size("x") == "540x1170"
    d.screen_size = lambda device_id: (720, 1600)
    assert d._stream_size("x") == "540x1200"
    d.screen_size = lambda device_id: (402, 874)
    assert d._stream_size("x") == "402x874"


def test_driver_screenshot_jpeg_prefers_stream_then_raw(tmp_path, monkeypatch):
    d = _driver(tmp_path)

    class MJ:
        seq = 0
        error = None

        def fresh(self, max_age=0.25):
            return b"\xff\xd8H264\xff\xd9"

    monkeypatch.setattr(d, "_ensure_mjpeg", lambda device_id: MJ())
    assert d.screenshot_jpeg("dev") == b"\xff\xd8H264\xff\xd9"

    monkeypatch.setattr(d, "_ensure_mjpeg", lambda device_id: None)
    monkeypatch.setattr(d, "_screenshot_jpeg_raw", lambda device_id, quality=60: b"\xff\xd8RAW\xff\xd9")
    assert d.screenshot_jpeg("dev") == b"\xff\xd8RAW\xff\xd9"


def test_driver_screenshot_jpeg_uses_raw_when_stream_no_frame(tmp_path, monkeypatch):
    d = _driver(tmp_path)
    w, h = 4, 2
    raw = struct.pack("<III", w, h, 1) + bytes([255, 0, 0, 255]) * (w * h)

    class MJ:
        seq = 0
        error = None

        def fresh(self, max_age=0.25):
            return None

    monkeypatch.setattr(d, "_ensure_mjpeg", lambda device_id: MJ())
    monkeypatch.setattr(d, "_shell", lambda device_id, *a, **k: raw)
    out = d.screenshot_jpeg("dev")
    assert out[:2] == b"\xff\xd8" and len(out) > 50


def test_android_stream_disabled_by_cfg(tmp_path):
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path, android_stream=False)
    d = AdbDriver(cfg)
    assert d._ensure_mjpeg("x") is None


def test_adb_stream_error_returns_none(tmp_path, monkeypatch):
    s = AdbMjpegStream("R5CX00FAKE01")
    s._consume(b"\xff\xd8X\xff\xd9")
    assert s.fresh() is not None
    s.error = "屏幕流中断"
    assert s.fresh() is None


def test_driver_raw_fallback_cache_ttl(tmp_path, monkeypatch):
    d = _driver(tmp_path)
    calls = {"n": 0}

    class MJ:
        seq = 3
        error = None

        def fresh(self, max_age=0.25):
            return None

    def fake_raw(device_id, quality=60):
        calls["n"] += 1
        return b"\xff\xd8RAW" + str(calls["n"]).encode() + b"\xff\xd9"

    monkeypatch.setattr(d, "_ensure_mjpeg", lambda device_id: MJ())
    monkeypatch.setattr(d, "_screenshot_jpeg_raw", fake_raw)
    a = d.screenshot_jpeg("dev")
    b = d.screenshot_jpeg("dev")
    assert a == b and calls["n"] == 1, "流静默时 raw 结果应命中缓存（seq 未变）"


def test_driver_never_raw_fallback_when_stream_has_frame(tmp_path, monkeypatch):
    """流有帧（哪怕旧）时不能再抓 raw：旧 H264 帧就是静止画面，raw 抓屏会挤占 adb 带宽拖慢 screenrecord。"""
    d = _driver(tmp_path)
    calls = {"n": 0}
    frames = [b"\xff\xd8OLD\xff\xd9", b"\xff\xd8OLD2\xff\xd9"]

    class MJ:
        seq = 9
        error = None

        def fresh(self, max_age=3600.0):
            calls["n"] += 1
            return frames[0]

    def boom(device_id, quality=60):
        raise AssertionError("不应回退 raw")

    monkeypatch.setattr(d, "_ensure_mjpeg", lambda device_id: MJ())
    monkeypatch.setattr(d, "_screenshot_jpeg_raw", boom)
    assert d.screenshot_jpeg("dev") == frames[0]
    MJ.error = "stream died"
    monkeypatch.setattr(d, "_screenshot_jpeg_raw", lambda device_id, quality=60: frames[1])
    assert d.screenshot_jpeg("dev") == frames[1]


def test_ffmpeg_args_passthrough_and_full_range():
    from phonectl.devices.adb_stream import FFMPEG_OUT_ARGS
    s = " ".join(FFMPEG_OUT_ARGS)
    assert "-fps_mode passthrough" in s, "不能用 -vf fps=N 做 CFR，会扣住 VFR 尾帧"
    assert "out_range=full" in s and "yuvj420p" in s, "H264 limited range 必须转 full range，否则画面发灰"


def test_ffmpeg_input_args_low_latency_probe():
    from phonectl.devices.adb_stream import FFMPEG_IN_ARGS
    s = " ".join(FFMPEG_IN_ARGS)
    assert "-probesize 32" in s and "-analyzeduration 0" in s, "裸 H264 实时管道必须关掉 5s 分析缓冲"
    assert "-threads 1" in s, "解码器帧级多线程会排队 8-16 帧（10-15fps 下 ≈0.8s 延迟）"
