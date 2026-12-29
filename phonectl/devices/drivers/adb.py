"""Android 驱动：adb + uiautomator dump，复用同一套 Driver 接口与感知链。

依赖：`adb` 在 PATH（Android platform-tools）；设备已开启 USB 调试并授权。
中文/非 ASCII 输入走 ADBKeyboard 广播（需在手机上装 ADBKeyboard 并设为当前输入法）；
未安装时 ASCII 文本可用 `input text`。
"""
from __future__ import annotations

import base64
import re
import shlex
import subprocess
import time
import xml.etree.ElementTree as ET
from typing import Any

from phonectl.config import Config, default_config
from phonectl.devices.drivers.base import DriverError
from phonectl.models import Device, Observation

BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")
SIZE_RE = re.compile(r"(?:Physical|Override) size:\s*(\d+)x(\d+)")


class AdbDriver:
    platform = "android"

    def __init__(self, cfg: Config | None = None, *, adb: str = "adb", timeout: float = 20.0):
        self.cfg = cfg or default_config()
        self.adb = adb
        self.timeout = timeout
        self._sizes: dict[str, tuple[int, int]] = {}
        self._mjpegs: dict[str, Any] = {}
        self._raw_cache: dict[str, tuple[float, bytes, int | None]] = {}

    # ---- 底层 ----
    def _run(self, args: list[str], *, serial: str | None = None, binary: bool = False,
             timeout: float | None = None) -> bytes | str:
        cmd = [self.adb]
        if serial:
            cmd += ["-s", serial]
        cmd += args
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=timeout or self.timeout)
        except FileNotFoundError as exc:
            raise DriverError("找不到 adb（安装 Android platform-tools 并加入 PATH）") from exc
        except subprocess.TimeoutExpired as exc:
            raise DriverError(f"adb 超时: {' '.join(args)}") from exc
        if proc.returncode != 0 and not binary:
            err = (proc.stderr or b"").decode(errors="replace")[:300]
            raise DriverError(f"adb 失败({proc.returncode}): {err}")
        if binary:
            if proc.returncode != 0:
                err = (proc.stderr or b"").decode(errors="replace")[:300]
                raise DriverError(f"adb 失败({proc.returncode}): {err}")
            return proc.stdout
        return (proc.stdout or b"").decode(errors="replace")

    def _shell(self, device_id: str, *args: str, binary: bool = False,
               timeout: float | None = None) -> bytes | str:
        if binary:
            return self._run(["exec-out", *args], serial=device_id, binary=True, timeout=timeout)
        return self._run(["shell", *args], serial=device_id, timeout=timeout)

    # ---- 设备 ----
    def list_devices(self) -> list[Device]:
        out = str(self._run(["devices", "-l"], timeout=10))
        devices: list[Device] = []
        for line in out.splitlines():
            parts = line.strip().split()
            if not parts or parts[0] == "List" or line.startswith("List of devices"):
                continue
            if len(parts) < 2:
                continue
            serial, state = parts[0], parts[1]
            model = ""
            for tok in parts[2:]:
                if tok.startswith("model:"):
                    model = tok.split(":", 1)[1].replace("_", " ")
            devices.append(Device(
                id=serial, platform="android", name=model or serial,
                state="ready" if state == "device" else "offline",
                meta={"adb_state": state},
            ))
        return devices

    # ---- 观测 ----
    def screen_size(self, device_id: str) -> tuple[int, int]:
        if device_id in self._sizes:
            return self._sizes[device_id]
        out = str(self._shell(device_id, "wm", "size"))
        sizes = SIZE_RE.findall(out)
        if not sizes:
            raise DriverError(f"读不到屏幕尺寸: {out[:120]!r}")
        w, h = sizes[-1]  # 有 Override size 时取后者
        size = (int(w), int(h))
        self._sizes[device_id] = size
        return size

    @staticmethod
    def _parse_nodes(xml_text: str) -> list[dict[str, Any]]:
        start = xml_text.find("<hierarchy")
        end = xml_text.rfind("</hierarchy>")
        if start < 0 or end < 0:
            return []
        try:
            root = ET.fromstring(xml_text[start:end + len("</hierarchy>")])
        except ET.ParseError:
            return []
        nodes: list[dict[str, Any]] = []
        for el in root.iter("node"):
            a = el.attrib
            m = BOUNDS_RE.search(a.get("bounds", ""))
            if not m:
                continue
            x1, y1, x2, y2 = (int(v) for v in m.groups())
            label = a.get("text") or a.get("content-desc") or ""
            cls = a.get("class", "")
            node: dict[str, Any] = {
                "type": cls.rsplit(".", 1)[-1] if cls else "",
                "label": label,
                "name": a.get("resource-id") or "",
                "value": a.get("text") or "",
                "rect": [x1, y1, max(1, x2 - x1), max(1, y2 - y1)],
                "visible": a.get("visible-to-user", "true") != "false",
            }
            if label or node["name"] or node["type"] in ("EditText", "Button", "TextView"):
                nodes.append(node)
        return nodes

    def observe(self, device_id: str) -> Observation:
        w, h = self.screen_size(device_id)
        xml_text = str(self._run(["exec-out", "uiautomator", "dump", "/dev/tty"],
                                 serial=device_id, timeout=30))
        nodes = self._parse_nodes(xml_text)
        text = " ".join(str(n.get("label") or "") for n in nodes if n.get("label")).strip()
        return Observation(device_id=device_id, screen_text=text, nodes=nodes, width=w, height=h)

    def screenshot(self, device_id: str) -> bytes:
        data = self._shell(device_id, "screencap", "-p", binary=True)
        assert isinstance(data, bytes)
        if not data.startswith(b"\x89PNG"):
            raise DriverError("adb screencap 没有返回 PNG")
        return data

    def screenshot_jpeg(self, device_id: str, quality: int = 60) -> bytes:
        """流式抓帧快速路径：优先 H.264 流（screenrecord + ffmpeg）最新帧；
        流不可用/刚启动未出帧时回退 raw screencap→JPEG（~0.58s）。"""
        try:
            mj = self._ensure_mjpeg(device_id)
        except Exception:  # noqa: BLE001
            mj = None
        # 流有帧就只用流帧：screenrecord 画面没变时本就不出新帧，旧帧就是当前画面，
        # 不能因为「0.25s 没新帧」就回退 raw screencap——10MB 的 screencap 会挤占 adb 带宽/设备 GPU，
        # 把 screenrecord 正排队编码的帧压住，动画前半段正常、后半段越刷越慢（并用旧/新帧来回跳）。
        if mj is not None and not mj.error:
            frame = mj.fresh()
            if frame:
                return frame
            # 流刚启动还没出首帧（静态画面 screenrecord 不发帧）：raw 截图兜底，按流 seq 缓存，
            # seq 不变就复用（静止画面不反复抓屏），流一出帧（含重新连上）立即改用流帧。
            seq_now = mj.seq
            cached = self._raw_cache.get(device_id)
            if cached is not None:
                cached_ts, cached_bytes, cached_seq = cached
                if cached_seq == seq_now and (time.time() - cached_ts) < 30.0:
                    return cached_bytes
            data = self._screenshot_jpeg_raw(device_id, quality)
            self._raw_cache[device_id] = (time.time(), data, seq_now)
            return data
        data = self._screenshot_jpeg_raw(device_id, quality)
        if mj is not None:
            self._raw_cache[device_id] = (time.time(), data, mj.seq)
        return data

    def _stream_size(self, device_id: str) -> str:
        """推流分辨率：宽度缩到 ≤540（1080x2340 → 540x1170），保持偶数。"""
        try:
            w, h = self.screen_size(device_id)
        except Exception:  # noqa: BLE001
            w, h = 1080, 2340
        scale = min(1.0, 540.0 / max(1, w))
        tw = max(2, int(round(w * scale / 2)) * 2)
        th = max(2, int(round(h * scale / 2)) * 2)
        return f"{tw}x{th}"

    def _ensure_mjpeg(self, device_id: str) -> Any:
        if not self.cfg.android_stream:
            return None
        import shutil as _shutil

        if _shutil.which("ffmpeg") is None:
            return None
        mj = self._mjpegs.get(device_id)
        if mj is not None:
            thread = mj._thread
            if thread is None or not thread.is_alive():
                mj.start()
            return mj
        backend = (getattr(self.cfg, "android_stream_backend", "scrcpy") or "scrcpy").lower()
        if backend == "scrcpy":
            try:
                from phonectl.devices.scrcpy_stream import ScrcpyMjpegStream, ensure_server_file

                server = ensure_server_file(self.cfg.data_root)
                _w, sh = self._stream_size(device_id).split("x")
                # scrcpy 的 max_size 限制的是长边（高度），540x1170 → max_size=1170
                mj = ScrcpyMjpegStream(
                    device_id, adb=self.adb, max_size=int(sh),
                    bit_rate=self.cfg.android_stream_bitrate,
                    fps=max(10, min(30, int(round(self.cfg.stream_fps)))),
                    server_path=server,
                )
                if mj.start():
                    self._mjpegs[device_id] = mj
                    return mj
                mj.close()
            except Exception:  # noqa: BLE001
                mj = None  # scrcpy 不可用（缺 jar/推送失败）→ 回退 screenrecord 后端
        from phonectl.devices.adb_stream import AdbMjpegStream

        mj = AdbMjpegStream(device_id, adb=self.adb, size=self._stream_size(device_id),
                            bit_rate=self.cfg.android_stream_bitrate,
                            fps=max(10, min(30, int(round(self.cfg.stream_fps)))))
        self._mjpegs[device_id] = mj
        thread = mj._thread
        if thread is None or not thread.is_alive():
            mj.start()
        return mj

    def _screenshot_jpeg_raw(self, device_id: str, quality: int = 60) -> bytes:
        """raw screencap（Android 10+ 头 12 字节 + RGBA）→ JPEG。

        实测 1080x2340：PNG 路径 ~1.06s / 2.5MB；raw 抓取 ~0.55s + 转码 0.03s / 73KB。
        """
        import io
        import struct

        from PIL import Image

        data = self._shell(device_id, "screencap", binary=True)
        assert isinstance(data, bytes)
        if data.startswith(b"\x89PNG"):
            from phonectl.stream import to_jpeg

            return to_jpeg(data, quality)
        if len(data) < 12:
            raise DriverError("adb screencap 返回为空")
        w, h, fmt = struct.unpack("<III", data[:12])
        raw = data[12:]
        if fmt == 1 and w > 0 and h > 0 and len(raw) >= w * h * 4:
            img = Image.frombuffer("RGBA", (w, h), raw[: w * h * 4], "raw", "RGBA", 0, 1).convert("RGB")
            # 与 H.264 流保持同一分辨率（宽 ≤540），避免回退帧/流帧来回切换时清晰度跳变
            if w > 540:
                nh = max(2, int(round(h * 540.0 / w / 2)) * 2)
                img = img.resize((540, nh))
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=quality)
            return buf.getvalue()
        from phonectl.stream import to_jpeg

        return to_jpeg(self.screenshot(device_id), quality)

    # ---- 动作 ----
    def tap(self, device_id: str, x: float, y: float, *, norm: bool = True) -> None:
        w, h = self.screen_size(device_id)
        px, py = (x * w, y * h) if norm else (x, y)
        px, py = int(round(px)), int(round(py))
        if not (0 <= px <= w and 0 <= py <= h):
            raise DriverError(f"点按越界 ({px},{py}) 不在 0..{w}×0..{h}")
        self._shell(device_id, "input", "tap", str(px), str(py))

    def swipe(self, device_id: str, x1: float, y1: float, x2: float, y2: float,
              duration_ms: int = 300, *, norm: bool = True) -> None:
        w, h = self.screen_size(device_id)
        if norm:
            x1, y1, x2, y2 = x1 * w, y1 * h, x2 * w, y2 * h
        self._shell(device_id, "input", "swipe", *(str(int(round(v))) for v in (x1, y1, x2, y2)),
                    str(int(duration_ms)))

    def type_text(self, device_id: str, text: str) -> None:
        if text.isascii():
            escaped = text.replace(" ", "%s")
            self._shell(device_id, "input", "text", shlex.quote(escaped))
            return
        payload = base64.b64encode(text.encode("utf-8")).decode()
        self._shell(device_id, "am", "broadcast", "-a", "ADB_INPUT_B64", "--es", "msg", payload)

    def press(self, device_id: str, key: str) -> None:
        code = {"home": "KEYCODE_HOME", "back": "KEYCODE_BACK"}.get(key)
        if not code:
            raise DriverError(f"未知按键: {key}")
        self._shell(device_id, "input", "keyevent", code)

    def launch(self, device_id: str, bundle: str) -> None:
        self._shell(device_id, "monkey", "-p", bundle, "-c", "android.intent.category.LAUNCHER", "1")
