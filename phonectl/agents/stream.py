"""Agent 二进制帧流解码：WS 收到的 H.264 Annex-B → ffmpeg → JPEG 最新帧缓存。

复用 `adb_stream` 的低延迟 ffmpeg 参数（-probesize 32 -analyzeduration 0 -threads 1、
full range、passthrough），供 AgentDriver.screenshot_jpeg / 设备墙 FramePump 使用。
"""
from __future__ import annotations

import subprocess
import threading
import time

from phonectl.devices.adb_stream import FFMPEG_OUT_ARGS
from phonectl.devices.wda_stream import extract_jpeg_frames

# Agent H.264 二进制帧：不能把 -probesize 压到 32：控制面从 GOP 中间接入 raw H264 时，过小的探测窗口
# 会让解复用器错位（ffmpeg: Invalid pts / Error submitting packet），只解出几帧就断。
# 4KB 探测 + analyzeduration 0 仍能低延迟起播，且离线/中途接入都能完整解码；passthrough 保持尾帧不滞后
# （编码器端 KEY_REPEAT_PREVIOUS_FRAME_AFTER=100ms 每 100ms 有重复帧）。
AGENT_FFMPEG_IN_ARGS = ["-probesize", "4096", "-analyzeduration", "0", "-threads", "1"]
AGENT_FFMPEG_OUT_ARGS = list(FFMPEG_OUT_ARGS)


class H264JpegDecoder:
    def __init__(self, ffmpeg: str = "ffmpeg") -> None:
        self.ffmpeg = ffmpeg
        self.latest: bytes | None = None
        self.seq = 0
        self.ts = 0.0
        self.error: str | None = None
        self.closed = False
        self._lock = threading.Lock()
        self._buffer = b""
        self._errlines: list[str] = []
        try:
            self._ff = subprocess.Popen(
                [ffmpeg, "-hide_banner", "-loglevel", "error", *AGENT_FFMPEG_IN_ARGS,
                 "-f", "h264", "-i", "pipe:0", *AGENT_FFMPEG_OUT_ARGS],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                start_new_session=True,
            )
        except Exception as exc:  # noqa: BLE001
            self.error = f"启动 ffmpeg 解码失败: {type(exc).__name__}: {exc}"
            self._ff = None  # type: ignore[assignment]
            return
        self._thread = threading.Thread(target=self._read, daemon=True, name="agent-h264-decoder")
        self._thread.start()
        proc = self._ff
        if proc is not None and proc.stderr is not None:
            threading.Thread(target=self._read_err, args=(proc,), daemon=True, name="agent-h264-stderr").start()

    def _read_err(self, ff: subprocess.Popen) -> None:
        try:
            assert ff.stderr is not None
            for raw in ff.stderr:
                line = raw.decode("utf-8", "ignore").strip()
                if line:
                    with self._lock:
                        self._errlines.append(line)
                        del self._errlines[:-20]
        except Exception:  # noqa: BLE001
            pass

    def _ffmpeg_tail(self) -> str:
        with self._lock:
            return " | ".join(self._errlines[-5:])

    def feed(self, data: bytes) -> None:
        ff = self._ff
        if ff is None or self.closed or ff.stdin is None:
            return
        if not data:
            return
        try:
            ff.stdin.write(data)
            ff.stdin.flush()
        except Exception as exc:  # noqa: BLE001
            tail = self._ffmpeg_tail()
            with self._lock:
                self.error = f"写入解码器失败: {type(exc).__name__}: {exc}" + (f"（ffmpeg: {tail}）" if tail else "")

    def _read(self) -> None:
        ff = self._ff
        if ff is None or ff.stdout is None:
            return
        buf = b""
        while True:
            try:
                chunk = ff.stdout.read1(65536)  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                chunk = b""
            if not chunk:
                break
            frames, buf = extract_jpeg_frames(buf, chunk)
            if frames:
                now = time.time()
                with self._lock:
                    self.latest = frames[-1]
                    self.seq += len(frames)
                    self.ts = now
                    self.error = None
        with self._lock:
            if not self.closed:
                tail = " | ".join(self._errlines[-5:])
                self.error = "H.264 解码流结束" + (f": {tail}" if tail else "")

    def fresh(self, max_age: float = 3.0) -> bytes | None:
        with self._lock:
            if self.error and self.latest is None:
                return None
            if self.latest and (time.time() - self.ts) <= max_age:
                return self.latest
        return None

    def close(self) -> None:
        self.closed = True
        ff = self._ff
        if ff is None:
            return
        try:
            if ff.stdin is not None:
                ff.stdin.close()
        except Exception:  # noqa: BLE001
            pass
        if ff.poll() is None:
            try:
                ff.terminate()
            except Exception:  # noqa: BLE001
                pass
