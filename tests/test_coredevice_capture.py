"""tests/test_coredevice_capture.py — CoreDevice screen-capture 采集源（fake runner）。"""
from __future__ import annotations

import io
from pathlib import Path

import pytest
from PIL import Image

from phonectl.devices.capture import CaptureError
from phonectl.devices.capture_coredevice import CoreDeviceCapture


def _write_png(path: Path, color=(10, 120, 200)):
    Image.new("RGB", (60, 130), color).save(path, format="PNG")


def test_coredevice_capture_png_to_jpeg(tmp_path):
    calls = []

    def runner(args, timeout):
        calls.append(list(args))
        out = Path(args[-1])
        _write_png(out)
        return "ok"

    cap = CoreDeviceCapture("UDID-IRON", runner=runner)
    raw = cap.frame_jpeg(quality=70)
    assert raw[:2] == b"\xff\xd8"  # JPEG
    img = Image.open(io.BytesIO(raw))
    assert img.size == (60, 130)
    assert calls[0][:4] == ["developer", "core-device", "screen-capture", "screenshot"]
    assert cap.calls == 1


def test_coredevice_capture_errors_and_close(tmp_path):
    def missing(args, timeout):
        return ""

    cap = CoreDeviceCapture("U", runner=missing)
    with pytest.raises(CaptureError, match="未生成截图文件"):
        cap.frame_jpeg()
    cap.close()
    with pytest.raises(CaptureError, match="已关闭"):
        cap.frame_jpeg()

    def boom(args, timeout):
        raise RuntimeError("tunnel down")

    cap2 = CoreDeviceCapture("U", runner=boom)
    with pytest.raises(CaptureError, match="coredevice_capture_error"):
        cap2.frame_jpeg()

    def badpng(args, timeout):
        Path(args[-1]).write_bytes(b"not-an-image")
        return ""

    cap3 = CoreDeviceCapture("U", runner=badpng)
    with pytest.raises(CaptureError):
        cap3.frame_jpeg()
