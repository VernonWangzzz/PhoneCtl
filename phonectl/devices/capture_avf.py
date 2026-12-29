"""HDMI/USB 采集卡采集源（OpenCV/AVFoundation，macOS 兜底方案）。

配置示例：PHONECTL_HID_DEVICES 里 capture={"kind":"avf","index":1}
无采集卡/未装 opencv 时在 frame_jpeg 阶段抛 CaptureError（fail-closed，不静默返回黑屏）。
"""
from __future__ import annotations

import time
from typing import Any, Callable

from phonectl.devices.capture import CaptureError, validate_image


class OpenCvCapture:
    def __init__(self, index: int = 0, *, cv2_module: Any = None, warmup_frames: int = 2,
                 cv2_factory: Callable[[], Any] | None = None):
        self.index = int(index)
        self._cv2_module = cv2_module
        self._cv2_factory = cv2_factory
        self.warmup_frames = int(warmup_frames)
        self._cap: Any = None
        self._cv2: Any = None
        self.closed = False
        self.last_error: str | None = None

    def _module(self) -> Any:
        if self._cv2 is not None:
            return self._cv2
        if self._cv2_module is not None:
            self._cv2 = self._cv2_module
            return self._cv2
        if self._cv2_factory is not None:
            self._cv2 = self._cv2_factory()
            return self._cv2
        try:
            import cv2  # type: ignore[import-not-found]
        except Exception as exc:  # noqa: BLE001
            raise CaptureError("缺少 opencv（pip install opencv-python-headless）") from exc
        self._cv2 = cv2
        return cv2

    def _open(self) -> Any:
        if self._cap is not None:
            return self._cap
        cv2 = self._module()
        try:
            cap = cv2.VideoCapture(self.index, getattr(cv2, "CAP_AVFOUNDATION", 0))
        except TypeError:
            cap = cv2.VideoCapture(self.index)
        except Exception as exc:  # noqa: BLE001
            raise CaptureError(f"打开采集卡失败: {exc}") from exc
        if cap is None or hasattr(cap, "isOpened") and not cap.isOpened():
            try:
                cap.release()
            except Exception:  # noqa: BLE001
                pass
            raise CaptureError(f"采集卡设备 {self.index} 未打开")
        self._cap = cap
        return cap

    def frame_jpeg(self, quality: int = 60) -> bytes:
        if self.closed:
            raise CaptureError("采集源已关闭")
        try:
            cv2 = self._module()
            cap = self._open()
            frame = None
            for _ in range(max(1, self.warmup_frames)):
                ok, frame = cap.read()
                if not ok or frame is None:
                    time.sleep(0.03)
            if frame is None or not ok:
                raise CaptureError("采集卡读取帧失败（未接 HDMI 采集卡或无信号）")
            q = max(1, min(100, int(quality)))
            ok2, enc = cv2.imencode(".jpg", frame, [int(getattr(cv2, "IMWRITE_JPEG_QUALITY", 1)), q])
            if not ok2:
                raise CaptureError("采集帧 JPEG 编码失败")
            raw = bytes(enc.tobytes() if hasattr(enc, "tobytes") else enc)
            return validate_image(raw)
        except CaptureError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise CaptureError(f"采集卡异常: {type(exc).__name__}: {exc}") from exc

    def close(self) -> None:
        self.closed = True
        cap, self._cap = self._cap, None
        if cap is not None:
            try:
                cap.release()
            except Exception:  # noqa: BLE001
                pass
