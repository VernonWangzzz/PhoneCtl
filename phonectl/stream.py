"""按设备共享的抓帧器：多订阅者只拉一份帧，供 MJPEG /stream 使用。"""
from __future__ import annotations

import io
import threading
import time
from typing import Any

from phonectl.service import AppState


def to_jpeg(data: bytes, quality: int = 60) -> bytes:
    if data[:2] == b"\xff\xd8":
        return data
    from PIL import Image

    img = Image.open(io.BytesIO(data)).convert("RGB")
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=quality)
    return out.getvalue()


class FramePump:
    def __init__(self, state: AppState, device_id: str, fps: float = 2.0, idle_timeout: float = 5.0):
        self.state = state
        self.device_id = device_id
        self.interval = 1.0 / max(0.2, min(30.0, fps))
        self.idle_timeout = idle_timeout
        self.latest: bytes | None = None
        self.version = 0
        self.error: str | None = None
        self.closed = False
        self.frames = 0
        self._subs = 0
        self._cond = threading.Condition()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def subscribe(self) -> None:
        with self._cond:
            self._subs += 1
            if self._thread is None or not self._thread.is_alive():
                self.closed = False
                self._thread = threading.Thread(target=self._run, daemon=True,
                                                name=f"frames-{self.device_id[:8]}")
                self._thread.start()
            self._cond.notify_all()

    def unsubscribe(self) -> None:
        with self._cond:
            self._subs = max(0, self._subs - 1)
            self._cond.notify_all()

    def _run(self) -> None:
        while not self._stop.is_set():
            with self._cond:
                if self._subs == 0:
                    self._cond.wait(timeout=self.idle_timeout)
                    if self._subs == 0:
                        self.closed = True
                        self._cond.notify_all()
                        return
            t0 = time.monotonic()
            try:
                drv = self.state.driver(self.device_id)
                fast = getattr(drv, "screenshot_jpeg", None)
                jpeg = fast(self.device_id) if fast is not None else to_jpeg(self.state.screenshot(self.device_id))
                with self._cond:
                    changed = jpeg != self.latest
                    if changed:
                        self.latest = jpeg
                        self.version += 1
                        self.frames += 1
                    self.error = None
                    if changed:
                        self._cond.notify_all()
            except Exception as exc:  # noqa: BLE001
                with self._cond:
                    self.error = f"{type(exc).__name__}: {exc}"
                    self._cond.notify_all()
            self._stop.wait(max(0.0, self.interval - (time.monotonic() - t0)))

    def wait_next(self, after_version: int, timeout: float = 5.0) -> tuple[int, bytes] | None:
        deadline = time.monotonic() + timeout
        with self._cond:
            while self.latest is None or self.version <= after_version:
                if self.closed:
                    return None
                if self.latest is None and self.error:
                    # 还没有任何帧且抓帧出错（锁屏/离线/WDA 掉了）：尽快返回，让上层给 503 而不是干等
                    return None
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._cond.wait(timeout=remaining)
            return self.version, self.latest

    def close(self) -> None:
        self._stop.set()
        with self._cond:
            self.closed = True
            self._cond.notify_all()


def get_pump(state: AppState, device_id: str, fps: float | None = None) -> FramePump:
    pumps: dict[str, FramePump] = getattr(state, "_frame_pumps", None) or {}
    if not hasattr(state, "_frame_pumps"):
        state._frame_pumps = pumps  # type: ignore[attr-defined]
    pump = pumps.get(device_id)
    if pump is None or pump.closed:
        eff_fps = fps or float(getattr(state.cfg, "stream_fps", 2.0))
        pump = FramePump(state, device_id, fps=eff_fps)
        pumps[device_id] = pump
    return pump


def close_all(state: AppState) -> None:
    for pump in (getattr(state, "_frame_pumps", None) or {}).values():
        pump.close()
