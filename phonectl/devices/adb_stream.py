"""Android 快速画面流：adb `screenrecord --output-format=h264` → ffmpeg 解码 → JPEG 帧。

为什么比 `adb exec-out screencap` 快：
- raw screencap 每帧要传 ~10MB 并受设备 GPU 读回限制（~0.55-1.0s/帧 ≈1.2-1.4fps）；
- screenrecord 由设备 H.264 硬件编码器推流（700x... 缩放 + 3Mbps），有画面变化时按 ~25fps 出帧，
  静态画面则不发帧（保持最后一帧即可）；ffmpeg 在 Mac 上解码成小 JPEG（540×1170 q5 ≈25-30KB）。
- 与 iOS 的 WdaMjpegStream 同样暴露 latest / fresh() / snapshot() 接口，供 AdbDriver.screenshot_jpeg 使用。
"""
from __future__ import annotations

import atexit
import subprocess
import threading
import time
from typing import Any

from phonectl.devices.wda_stream import extract_jpeg_frames


# 关键：ffmpeg 默认 analyzeduration=5s/probesize=5MB，对实时裸 H264 管道会先缓冲几百 KB/几秒
# 才开始吐帧（实测低码率流延迟 1.5-2.8s）；限成 32B/0 立即探测，出帧延迟降到 0.1-0.2s。
# 另外默认解码器帧级多线程会排队 8-16 帧才吐（scrcpy 10-15fps 重复帧下 ≈0.8s 延迟），强制单线程解码。
FFMPEG_IN_ARGS = ["-probesize", "32", "-analyzeduration", "0", "-threads", "1"]

# H264 通常是 limited range(tv)：直接编 MJPEG 会把白 252 压成 233（画面发灰发暗）。
# 必须显式转 full range(yuvj420p)；同时用 passthrough 避免 fps 滤镜扣住/丢掉 VFR 尾帧。
FFMPEG_OUT_ARGS = [
    "-fps_mode", "passthrough",
    "-vf", "scale=out_range=full,format=yuvj420p",
    "-strict", "-1", "-q:v", "4", "-flush_packets", "1", "-f", "mjpeg", "pipe:1",
]


class AdbMjpegStream:
    def __init__(self, serial: str, *, adb: str = "adb", ffmpeg: str = "ffmpeg",
                 size: str = "540x1170", bit_rate: int = 4_000_000, fps: int = 15,
                 time_limit: int = 170):
        self.serial = serial
        self.adb = adb
        self.ffmpeg = ffmpeg
        self.size = size
        self.bit_rate = bit_rate
        self.fps = fps
        self.time_limit = time_limit
        self.latest: bytes | None = None
        self.seq = 0
        self.ts = 0.0
        self.error: str | None = None
        self._adb_p: subprocess.Popen | None = None
        self._ff_p: subprocess.Popen | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._buffer = bytearray()

    # ---- 生命周期 ----
    def start(self) -> bool:
        if self._thread is not None and self._thread.is_alive():
            return True
        self._stop.clear()
        if not self._launch():
            return False
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name=f"adb-mjpeg-{self.serial[-6:]}")
        self._thread.start()
        atexit.register(self.close)
        return True

    def _launch(self) -> bool:
        try:
            adb_p = subprocess.Popen(
                [self.adb, "-s", self.serial, "exec-out", "screenrecord", "--output-format=h264",
                 "--size", self.size, "--bit-rate", str(self.bit_rate),
                 "--time-limit", str(self.time_limit), "-"],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            ff = subprocess.Popen(
                [self.ffmpeg, "-hide_banner", "-loglevel", "error",
                 *FFMPEG_IN_ARGS,
                 "-f", "h264", "-i", "pipe:0", *FFMPEG_OUT_ARGS],
                stdin=adb_p.stdout, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            try:
                if adb_p.stdout is not None:
                    adb_p.stdout.close()
            except Exception:  # noqa: BLE001
                pass
            self._adb_p, self._ff_p = adb_p, ff
            return True
        except Exception as exc:  # noqa: BLE001
            self.error = f"启动 Android 画面流失败: {type(exc).__name__}: {exc}"
            return False

    def _stop_procs(self) -> None:
        for p in (self._ff_p, self._adb_p):
            if p is not None and p.poll() is None:
                try:
                    p.terminate()
                except Exception:  # noqa: BLE001
                    pass

    def _run(self) -> None:
        while not self._stop.is_set():
            ff = self._ff_p
            stream = ff.stdout if ff is not None else None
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
            self._stop_procs()
            with self._lock:
                self.error = "Android 画面流中断（screenrecord 结束/断开），重连中"
            if self._stop.wait(1.5):
                break
            self._launch()

    def close(self) -> None:
        self._stop.set()
        self._stop_procs()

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

    def fresh(self, max_age: float = 3600.0) -> bytes | None:
        """Android 流是「画面变化才出帧」，旧帧=屏幕没变，所以默认不按年龄过期；
        流断了（error 非空）返回 None，让驱动层回退 raw 截图而不是一直拿旧帧。"""
        with self._lock:
            if self.error:
                return None
            if self.latest and (time.time() - self.ts) <= max_age:
                return self.latest
        return None

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {"seq": self.seq, "age": round(time.time() - self.ts, 2) if self.ts else None,
                    "bytes": len(self.latest or b""), "error": self.error}
