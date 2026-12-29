from __future__ import annotations

import io
import shutil

import pytest
from PIL import Image

from phonectl.config import Config
from phonectl.devices import scrcpy_stream as ss_mod
from phonectl.devices.drivers.adb import AdbDriver
from phonectl.devices.scrcpy_stream import (
    SCRCPY_SERVER_NAME,
    SCRCPY_SERVER_SHA256,
    ScrcpyMjpegStream,
    ensure_server_file,
)


def make_jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), (255, 0, 0)).save(buf, format="JPEG")
    return buf.getvalue()


def test_ensure_server_file_uses_env_override(tmp_path, monkeypatch):
    fake = tmp_path / "my-scrcpy-server"
    fake.write_bytes(b"PK\x03\x04fake")
    monkeypatch.setenv("PHONECTL_SCRCPY_SERVER", str(fake))
    assert ensure_server_file(tmp_path / "data") == fake


def test_ensure_server_file_env_missing_raises(tmp_path, monkeypatch):
    monkeypatch.setenv("PHONECTL_SCRCPY_SERVER", str(tmp_path / "nope"))
    with pytest.raises(RuntimeError):
        ensure_server_file(tmp_path / "data")


def test_ensure_server_file_no_download_raises(tmp_path, monkeypatch):
    # 隔离内置目录（仓库 third_party/scrcpy 现在自带 server）：只测「找不到且禁止下载」要报错
    monkeypatch.setattr(ss_mod, "_bundled_dirs", lambda: [])
    monkeypatch.delenv("PHONECTL_SCRCPY_SERVER", raising=False)
    monkeypatch.setenv("PHONECTL_SCRCPY_AUTODOWNLOAD", "0")
    with pytest.raises(RuntimeError):
        ensure_server_file(tmp_path / "data")


def test_ensure_server_file_existing_bad_hash_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr(ss_mod, "_bundled_dirs", lambda: [])
    monkeypatch.delenv("PHONECTL_SCRCPY_SERVER", raising=False)
    monkeypatch.setenv("PHONECTL_SCRCPY_AUTODOWNLOAD", "0")
    data = tmp_path / "data"
    data.mkdir()
    (data / SCRCPY_SERVER_NAME).write_bytes(b"PK\x03\x04not-the-official-jar")
    with pytest.raises(RuntimeError):
        ensure_server_file(data)


def test_scrcpy_stream_consumes_frames_and_errors():
    s = ScrcpyMjpegStream("dev", server_path="/tmp/none")
    jpg = make_jpeg()
    s._consume(jpg)
    assert s.latest == jpg and s.seq == 1
    assert s.fresh() == jpg
    snap = s.snapshot()
    assert snap["bytes"] == len(jpg) and snap["error"] is None
    s.error = "断流"
    assert s.fresh() is None


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="需要 ffmpeg")
def test_adb_driver_uses_scrcpy_backend_first(tmp_path, monkeypatch):
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path,
                 android_stream=True, android_stream_backend="scrcpy")
    d = AdbDriver(cfg)
    d._stream_size = lambda device_id: "540x1170"  # type: ignore[method-assign]

    created = {}

    class FakeScrcpy:
        def __init__(self, serial, **kw):
            created["kw"] = kw
            self._thread = None
            self.latest = b"\xff\xd8S\xff\xd9"
            self.seq = 1
            self.error = None

        def start(self):
            return True

        def close(self):
            pass

        def fresh(self, max_age=3600.0):
            return self.latest

        def snapshot(self):
            return {}

    monkeypatch.setenv("PHONECTL_SCRCPY_SERVER", str(tmp_path / "srv"))
    (tmp_path / "srv").write_bytes(b"PK")
    monkeypatch.setattr("phonectl.devices.scrcpy_stream.ScrcpyMjpegStream", FakeScrcpy)
    mj = d._ensure_mjpeg("dev")
    assert isinstance(mj, FakeScrcpy)
    assert created["kw"]["max_size"] == 1170  # 长边（高度），宽 540
    assert created["kw"]["fps"] == 15


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="需要 ffmpeg")
def test_adb_driver_falls_back_to_screenrecord_when_scrcpy_unavailable(tmp_path, monkeypatch):
    monkeypatch.delenv("PHONECTL_SCRCPY_SERVER", raising=False)
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path,
                 android_stream=True, android_stream_backend="scrcpy")
    d = AdbDriver(cfg)
    d._stream_size = lambda device_id: "540x1170"  # type: ignore[method-assign]

    class FakeAdbMjpeg:
        def __init__(self, serial, **kw):
            self._thread = None

        def start(self):
            return True

        def fresh(self, max_age=3600.0):
            return None

    monkeypatch.setattr("phonectl.devices.adb_stream.AdbMjpegStream", FakeAdbMjpeg)
    mj = d._ensure_mjpeg("dev")
    assert isinstance(mj, FakeAdbMjpeg)
