"""iOS 快速画面源：WDA 自带 MJPEG 服务器（设备 9100 端口）。

用 iPhone Use 的 tooling/screen-stream.mjs
经 usbmux 直连 WDA MJPEG 端口，常驻读取 JPEG 帧；并沿用 WDA 的
`mjpegServer*` 画质设置（预设见 PRESETS）把帧率/体积调到 20+ fps。

与 PuaClient 的 /screenshot 抓帧（~0.45s/帧）相比，这里帧已在本地，
`fresh()` 直接返回最新帧；锁屏/断流时 latest 变旧，由 WdaDriver 回退到
常规截图以触发正确的 locked 报错。
"""
from __future__ import annotations

import atexit
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

# 与 ios-ctl 相同的实测预设（iPhone 16 Pro：fast ≈ 20-23fps / 422x918 / ~100KB/帧）
PRESETS: dict[str, dict[str, int]] = {
    "turbo": {"mjpegServerFramerate": 30, "mjpegScalingFactor": 25, "mjpegServerScreenshotQuality": 10},
    "fast": {"mjpegServerFramerate": 30, "mjpegScalingFactor": 35, "mjpegServerScreenshotQuality": 15},
    "sharp": {"mjpegServerFramerate": 12, "mjpegScalingFactor": 100, "mjpegServerScreenshotQuality": 50},
    "default": {"mjpegServerFramerate": 10, "mjpegScalingFactor": 100, "mjpegServerScreenshotQuality": 25},
}


def configure_wda_mjpeg(wda_port: int, mode: str = "fast", timeout: float = 8.0) -> bool:
    """给当前 WDA 会话下发 MJPEG 画质设置（WDA 的 MJPEG 服务器是全局设置）。"""
    preset = PRESETS.get(mode)
    if not preset:
        return False
    import httpx

    base = f"http://127.0.0.1:{wda_port}"
    try:
        r = httpx.get(f"{base}/sessions", timeout=timeout)
        data = r.json()
        sid = data.get("sessionId") or (data.get("value") or {}).get("sessionId")
        if not isinstance(sid, str) or len(sid) < 10:
            return False
        resp = httpx.post(f"{base}/session/{sid}/appium/settings",
                          json={"settings": preset}, timeout=timeout)
        return resp.status_code == 200
    except Exception:  # noqa: BLE001
        return False


def extract_jpeg_frames(buffer: bytes, data: bytes) -> tuple[list[bytes], bytes]:
    """从 JPEG 字节流里切出完整帧（FFD8…FFD9），返回 (frames, 剩余 buffer)。"""
    buf = buffer + data
    frames: list[bytes] = []
    while True:
        start = buf.find(b"\xff\xd8")
        if start < 0:
            buf = buf[-1:]
            break
        end = buf.find(b"\xff\xd9", start + 2)
        if end < 0:
            buf = buf[start:]
            break
        frames.append(buf[start:end + 2])
        buf = buf[end + 2:]
    return frames, (buf[-2_000_000:] if len(buf) > 2_000_000 else buf)


class WdaMjpegStream:
    """常驻读取 WDA MJPEG：latest = 最近一帧 JPEG，ts = 收到时间。"""

    def __init__(self, udid: str, forward_dir: Path | str, device_port: int = 9100):
        self.udid = udid
        self.forward_dir = Path(forward_dir)
        self.device_port = device_port
        self.latest: bytes | None = None
        self.seq = 0
        self.ts = 0.0
        self.error: str | None = None
        self._proc: subprocess.Popen | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._buffer = bytearray()

    # ---- 生命周期 ----
    def start(self) -> bool:
        script = self.forward_dir / "screen-stream.mjs"
        if not script.is_file():
            self.error = f"缺少 {script}（先跑过 iPhone Use 安装/forward 会把 tooling 拷到 runtime/forward）"
            return False
        if self._thread is not None and self._thread.is_alive():
            return True
        self._stop.clear()
        if not self._launch():
            return False
        self._thread = threading.Thread(target=self._run, daemon=True, name=f"wda-mjpeg-{self.udid[:8]}")
        self._thread.start()
        atexit.register(self.close)
        return True

    def _launch(self) -> bool:
        try:
            self._proc = subprocess.Popen(
                ["node", str(self.forward_dir / "screen-stream.mjs"), self.udid, str(self.device_port)],
                cwd=str(self.forward_dir), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, start_new_session=True,
            )
            return True
        except Exception as exc:  # noqa: BLE001
            self.error = f"启动画面流失败: {type(exc).__name__}: {exc}"
            return False

    def _run(self) -> None:
        while not self._stop.is_set():
            proc = self._proc
            stream = proc.stdout if proc is not None else None
            if stream is not None:
                while not self._stop.is_set():
                    try:
                        chunk = stream.read1(65536)  # type: ignore[attr-defined]
                    except Exception:  # noqa: BLE001
                        chunk = b""
                    if not chunk:
                        break
                    self._consume(chunk)
            if self._stop.is_set():
                break
            with self._lock:
                self.error = "WDA MJPEG 流中断（可能锁屏/WDA 重启），重连中"
            if proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                except Exception:  # noqa: BLE001
                    pass
            if self._stop.wait(2.0):
                break
            if not self._launch():
                self._stop.wait(3.0)

    def close(self) -> None:
        self._stop.set()
        p = self._proc
        if p is not None and p.poll() is None:
            try:
                p.terminate()
            except Exception:  # noqa: BLE001
                pass

    # ---- 帧解析 ----
    def _consume(self, data: bytes) -> None:
        frames, rest = extract_jpeg_frames(bytes(self._buffer), data)
        self._buffer = bytearray(rest)
        if frames:
            now = time.time()
            with self._lock:
                self.latest = frames[-1]
                self.seq += len(frames)
                self.ts = now
                self.error = None

    def fresh(self, max_age: float = 2.5) -> bytes | None:
        """返回最近一帧（不旧于 max_age 秒）；过期/没有则 None。"""
        with self._lock:
            if self.latest and (time.time() - self.ts) <= max_age:
                return self.latest
        return None

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {"seq": self.seq, "age": round(time.time() - self.ts, 2) if self.ts else None,
                    "bytes": len(self.latest or b""), "error": self.error}
