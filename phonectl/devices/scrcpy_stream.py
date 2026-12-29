"""Android 低延迟画面流（scrcpy-server 方案，替代 screenrecord）。

为什么换成 scrcpy（开源做法，见 scrcpy 开发者文档「屏幕视频编码」）：
- scrcpy-server 用 MediaCodec + Surface 编码，并设置 `KEY_REPEAT_PREVIOUS_FRAME_AFTER`，
  正好解决 screenrecord 的两个坑：① 画面不变时启动不发帧；② 快速运动后最后一帧质量差/尾帧卡住。
- `screenrecord` 是 VFR 且编码器会扣住尾部帧、静态时完全不出帧，长动画后半段容易丢帧/停顿。
- scrcpy-server 还带 low-latency 编码选项、支持 `raw_stream=true` 直接输出纯 H.264 Annex-B，
  不需要解析 scrcpy 的包协议，管道给 ffmpeg 转 MJPEG 即可（与 screenrecord 后端同一套帧解析）。

实现要点：
- 自动下载固定版本 `scrcpy-server-v5.1`（校验 SHA256）到 data_root；可用 `PHONECTL_SCRCPY_SERVER`
  指定本地文件、`PHONECTL_SCRCPY_AUTODOWNLOAD=0` 禁止自动下载。
- 每个设备用随机 `scid` 开独立端口：`adb forward tcp:<port> localabstract:scrcpy_<scid>` +
  服务端 `tunnel_forward=true`；退出时 `adb forward --remove` 并 `pkill -f scid=<scid>` 清理设备端进程。
- 暴露与 AdbMjpegStream / WdaMjpegStream 相同的 `latest / seq / ts / fresh() / snapshot()` 接口。
"""
from __future__ import annotations

import atexit
import hashlib
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

from phonectl.devices.adb_stream import FFMPEG_IN_ARGS, FFMPEG_OUT_ARGS
from phonectl.devices.wda_stream import extract_jpeg_frames

SCRCPY_VERSION = "5.1"
SCRCPY_SERVER_NAME = f"scrcpy-server-v{SCRCPY_VERSION}"
SCRCPY_SERVER_URL = (
    f"https://github.com/Genymobile/scrcpy/releases/download/"
    f"v{SCRCPY_VERSION}/{SCRCPY_SERVER_NAME}"
)
SCRCPY_SERVER_SHA256 = "7adb82c9634e015df3b34d7eef44a2a0fde4cd2a5d302a886e438e47f15c1739"
DEVICE_JAR_PATH = f"/data/local/tmp/{SCRCPY_SERVER_NAME}"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _bundled_dirs() -> list[Path]:
    """随包/随仓内置的 scrcpy-server 候选目录（离线可用，不联网）。"""
    dirs: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        dirs.append(Path(meipass) / "assets" / "scrcpy")
    dirs.append(Path(__file__).resolve().parents[2] / "third_party" / "scrcpy")
    return dirs


def locate_server_file(data_root: Path) -> Path | None:
    """查找已有 scrcpy-server（不下载、不抛错；doctor / 自检用）。

    顺序：`PHONECTL_SCRCPY_SERVER` env → data_root 已有（sha 对）→ 内置目录（sha 校验）。
    """
    env = os.environ.get("PHONECTL_SCRCPY_SERVER")
    if env:
        p = Path(env).expanduser()
        if p.is_file():
            return p
    dest = Path(data_root) / SCRCPY_SERVER_NAME
    if dest.is_file() and _sha256(dest) == SCRCPY_SERVER_SHA256:
        return dest
    for d in _bundled_dirs():
        cand = d / SCRCPY_SERVER_NAME
        if cand.is_file():
            if _sha256(cand) == SCRCPY_SERVER_SHA256:
                return cand
            print(f"⚠ 内置 {cand} 校验不符（sha256），忽略", file=sys.stderr)
    return None


def ensure_server_file(data_root: Path) -> Path:
    """返回本地 scrcpy-server jar 路径；缺失时从官方 GitHub Release 下载并校验 SHA256。

    顺序：`PHONECTL_SCRCPY_SERVER` env → data_root 已有（sha 对）→ 内置目录（sha 校验）
    → 自动下载（`PHONECTL_SCRCPY_AUTODOWNLOAD=0` 时抛错）。
    """
    env = os.environ.get("PHONECTL_SCRCPY_SERVER")
    if env:
        p = Path(env).expanduser()
        if p.is_file():
            return p
        raise RuntimeError(f"PHONECTL_SCRCPY_SERVER 指向的文件不存在: {p}")
    dest = Path(data_root) / SCRCPY_SERVER_NAME
    found = locate_server_file(data_root)
    if found is not None:
        return found
    if os.environ.get("PHONECTL_SCRCPY_AUTODOWNLOAD", "1") == "0":
        raise RuntimeError(
            f"缺少 {SCRCPY_SERVER_NAME}（自动下载已关闭），"
            f"请放到 {dest} 或设置 PHONECTL_SCRCPY_SERVER"
        )
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    try:
        with urllib.request.urlopen(SCRCPY_SERVER_URL, timeout=30) as resp, open(tmp, "wb") as out:
            while True:
                buf = resp.read(1 << 18)
                if not buf:
                    break
                out.write(buf)
    except Exception as exc:  # noqa: BLE001
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"下载 {SCRCPY_SERVER_NAME} 失败: {type(exc).__name__}: {exc}") from exc
    digest = _sha256(tmp)
    if digest != SCRCPY_SERVER_SHA256:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"{SCRCPY_SERVER_NAME} SHA256 校验失败: {digest}")
    os.replace(tmp, dest)
    return dest


class ScrcpyMjpegStream:
    def __init__(self, serial: str, *, adb: str = "adb", ffmpeg: str = "ffmpeg",
                 max_size: int = 1170, bit_rate: int = 4_000_000, fps: int = 15,
                 server_path: Path | str | None = None,
                 device_jar: str = DEVICE_JAR_PATH):
        self.serial = serial
        self.adb = adb
        self.ffmpeg = ffmpeg
        self.max_size = int(max_size)
        self.bit_rate = int(bit_rate)
        self.fps = int(fps)
        self.server_path = Path(server_path).expanduser() if server_path else None
        self.device_jar = device_jar
        self.latest: bytes | None = None
        self.seq = 0
        self.ts = 0.0
        self.error: str | None = None
        self._thread: threading.Thread | None = None
        self._sock: socket.socket | None = None
        self._srv_p: subprocess.Popen | None = None
        self._ff_p: subprocess.Popen | None = None
        self._port: int | None = None
        self._scid: str | None = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._buffer = bytearray()
        self._pushed_jar: Path | None = None

    # ---- 生命周期 ----
    def start(self) -> bool:
        if self._thread is not None and self._thread.is_alive():
            return True
        self._stop.clear()
        if not self._launch():
            return False
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name=f"scrcpy-mjpeg-{self.serial[-6:]}")
        self._thread.start()
        atexit.register(self.close)
        return True

    def _adb(self, *args: str, timeout: float = 15.0) -> subprocess.CompletedProcess:
        return subprocess.run([self.adb, "-s", self.serial, *args],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)

    def _launch(self) -> bool:
        self._cleanup()
        try:
            if self.server_path is None:
                from phonectl.config import Config
                self.server_path = ensure_server_file(Config().data_root)
            jar = self.server_path
            if not jar.is_file():
                raise RuntimeError(f"scrcpy-server 不存在: {jar}")
            if self._pushed_jar != jar:
                r = self._adb("push", str(jar), self.device_jar, timeout=30)
                if r.returncode != 0:
                    raise RuntimeError(
                        f"push scrcpy-server 失败: {r.stderr.decode(errors='replace')[:160]}"
                    )
                self._pushed_jar = jar
            # 找空闲本地端口 + 随机 scid（scrcpy 的 socket 名随 scid 变化, 多设备/多实例不冲突）
            probe = socket.socket()
            probe.bind(("127.0.0.1", 0))
            port = int(probe.getsockname()[1])
            probe.close()
            # scid 是 32 位有符号十六进制整数（Java Integer.parseInt(hex)），必须 < 0x80000000
            scid = f"{secrets.randbelow(0x7FFFFFFF):08x}"
            sock_name = f"scrcpy_{scid}"
            r = self._adb("forward", f"tcp:{port}", f"localabstract:{sock_name}")
            if r.returncode != 0:
                raise RuntimeError(f"adb forward 失败: {r.stderr.decode(errors='replace')[:160]}")
            self._port, self._scid = port, scid
            args = [
                f"CLASSPATH={self.device_jar}", "app_process", "/",
                "com.genymobile.scrcpy.Server", SCRCPY_VERSION,
                f"scid={scid}", "log_level=error",
                f"max_size={self.max_size}", f"max_fps={self.fps}",
                f"video_bit_rate={self.bit_rate}",
                "tunnel_forward=true", "audio=false", "control=false",
                "cleanup=false", "raw_stream=true",
            ]
            srv = subprocess.Popen(
                [self.adb, "-s", self.serial, "shell", *args],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            self._srv_p = srv
            sock: socket.socket | None = None
            first = b""
            deadline = time.time() + 6.0
            while time.time() < deadline and not self._stop.is_set():
                try:
                    s = socket.create_connection(("127.0.0.1", port), timeout=0.5)
                except OSError:
                    time.sleep(0.1)
                    continue
                # adb forward 的本地监听在 server 还没起来时也会 accept，但马上 EOF；
                # 必须读到第一块 H.264 数据才算真正连上（否则会空转重连）。
                try:
                    s.settimeout(1.5)
                    first = s.recv(65536)
                except OSError:
                    first = b""
                if first:
                    sock = s
                    break
                s.close()
                time.sleep(0.1)
            if sock is None:
                raise RuntimeError("连接 scrcpy-server 超时（6s 未收到视频数据）")
            sock.settimeout(None)
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
            self._sock = sock
            ff = subprocess.Popen(
                [self.ffmpeg, "-hide_banner", "-loglevel", "error", *FFMPEG_IN_ARGS,
                 "-f", "h264", "-i", "pipe:0", *FFMPEG_OUT_ARGS],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            self._ff_p = ff
            threading.Thread(target=self._forward, args=(sock, ff, first), daemon=True,
                             name=f"scrcpy-fwd-{self.serial[-6:]}").start()
            return True
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                self.error = f"启动 scrcpy 画面流失败: {type(exc).__name__}: {exc}"
            self._cleanup()
            return False

    def _forward(self, sock: socket.socket, ff: subprocess.Popen, first: bytes = b"") -> None:
        try:
            if first and ff.stdin is not None:
                ff.stdin.write(first)
                ff.stdin.flush()
            while not self._stop.is_set():
                chunk = sock.recv(65536)
                if not chunk:
                    break
                if ff.stdin is None or ff.poll() is not None:
                    break
                ff.stdin.write(chunk)
                ff.stdin.flush()
        except Exception:  # noqa: BLE001
            pass
        finally:
            try:
                if ff.stdin is not None:
                    ff.stdin.close()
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
            self._cleanup()
            with self._lock:
                self.error = "scrcpy 画面流中断（服务端退出/设备断开），重连中"
            if self._stop.wait(1.5):
                break
            if not self._launch():
                if self._stop.wait(1.5):
                    break

    def _cleanup(self) -> None:
        sock, self._sock = self._sock, None
        if sock is not None:
            try:
                sock.close()
            except Exception:  # noqa: BLE001
                pass
        for attr in ("_ff_p", "_srv_p"):
            p = getattr(self, attr)
            setattr(self, attr, None)
            if p is not None and p.poll() is None:
                try:
                    p.terminate()
                except Exception:  # noqa: BLE001
                    pass
        port, self._port = self._port, None
        if port:
            try:
                self._adb("forward", "--remove", f"tcp:{port}", timeout=8)
            except Exception:  # noqa: BLE001
                pass
        scid, self._scid = self._scid, None
        if scid:
            try:
                self._adb("shell", f"pkill -f scid={scid}", timeout=8)
            except Exception:  # noqa: BLE001
                pass

    def close(self) -> None:
        self._stop.set()
        self._cleanup()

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
