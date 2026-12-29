"""tests/test_capture.py — 采集源协议与帧校验。"""
from __future__ import annotations

import pytest

from phonectl.devices.capture import CaptureError, StaticCapture, validate_image

JPEG = b"\xff\xd8\xff\xe0x\xff\xd9"
PNG = b"\x89PNG\r\n\x1a\nx"


def test_validate_image_formats():
    assert validate_image(JPEG) == JPEG
    assert validate_image(PNG) == PNG
    for bad in (b"", b"GIF89a", b"\x00\x01\x02\x03"):
        with pytest.raises(CaptureError):
            validate_image(bad)


def test_static_capture_lifecycle():
    cap = StaticCapture(JPEG)
    assert cap.frame_jpeg(50) == JPEG
    assert cap.calls == 1
    cap.close()
    with pytest.raises(CaptureError, match="已关闭"):
        cap.frame_jpeg()
    cap2 = StaticCapture(JPEG, fail="断开")
    with pytest.raises(CaptureError, match="断开"):
        cap2.frame_jpeg()
