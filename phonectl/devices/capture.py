"""画面采集源协议（HID/无 WDA 设备用）：返回 JPEG 帧。"""
from __future__ import annotations

from typing import Protocol


class CaptureError(RuntimeError):
    pass


class CaptureSource(Protocol):
    def frame_jpeg(self, quality: int = 60) -> bytes: ...

    def close(self) -> None: ...


def validate_image(data: bytes) -> bytes:
    """确认帧是 JPEG 或 PNG 魔数；空/未知格式抛 CaptureError。"""
    if not data:
        raise CaptureError("采集源返回空画面")
    if data[:2] == b"\xff\xd8":
        return data
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return data
    raise CaptureError(f"未知画面格式（前 4 字节 {data[:4]!r}）")


class StaticCapture:
    """固定帧采集源：测试/离线验证用。"""

    def __init__(self, frame: bytes, *, fail: str | None = None):
        self.frame = frame
        self.fail = fail
        self.calls = 0
        self.closed = False

    def frame_jpeg(self, quality: int = 60) -> bytes:
        self.calls += 1
        if self.closed:
            raise CaptureError("采集源已关闭")
        if self.fail:
            raise CaptureError(self.fail)
        return validate_image(self.frame)

    def close(self) -> None:
        self.closed = True


class FileCapture:
    """从本地文件读取画面（离线/无硬件联调与离线验证用）。"""

    def __init__(self, path: str | Path, *, fail: str | None = None):
        from pathlib import Path as _Path

        self.path = _Path(path).expanduser()
        self.fail = fail
        self.calls = 0
        self.closed = False

    def frame_jpeg(self, quality: int = 60) -> bytes:
        self.calls += 1
        if self.closed:
            raise CaptureError("采集源已关闭")
        if self.fail:
            raise CaptureError(self.fail)
        try:
            return validate_image(self.path.read_bytes())
        except FileNotFoundError as exc:
            raise CaptureError(f"画面文件不存在: {self.path}") from exc
        except OSError as exc:
            raise CaptureError(f"读取画面文件失败: {exc}") from exc

    def close(self) -> None:
        self.closed = True
