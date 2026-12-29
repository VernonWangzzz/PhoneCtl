"""AgentDriver：把出站 WS Agent 上的设备接入统一 Driver 接口。

控制面本地 WDA/ADB 驱动继续可用；通过 `AgentRegistry` 注册的 Android/iOS/鸿蒙 Agent
设备也会以 `Device(meta.remote=True)` 出现在设备列表里，并能被现有流程引擎/AI/设备墙使用。
所有 RPC 失败统一抛 `DriverError`（与其它驱动一致，HTTP 层回 503）。
"""
from __future__ import annotations

import base64
import io
import time
from typing import Any

from phonectl.agents.registry import AgentError, AgentRegistry
from phonectl.devices.drivers.base import DriverError
from phonectl.models import Device, Observation

_VALID_PLATFORMS = {"ios", "android", "harmony", "pc", "web"}
_TIMEOUTS = {
    "device.observe": 40.0,
    "device.screenshot": 20.0,
    "device.repair": 60.0,
    "app.launch": 40.0,
}


class AgentDriver:
    platform = "agent"

    def __init__(self, registry: AgentRegistry):
        self.registry = registry
        self._shot_cache: dict[str, tuple[float, bytes]] = {}

    def list_devices(self) -> list[Device]:
        out: list[Device] = []
        for ag in self.registry.list_agents():
            for dev in ag.get("devices", []):
                did = str(dev.get("id") or "")
                if not did:
                    continue
                plat = str(dev.get("platform") or "unknown").lower()
                if plat not in _VALID_PLATFORMS:
                    plat = "unknown"
                out.append(Device(
                    id=did,
                    platform=plat,  # type: ignore[arg-type]
                    name=str(dev.get("name") or f"{ag.get('name') or ag.get('agent_id')} {did}"),
                    state="ready",
                    meta={
                        "remote": True,
                        "agent_id": ag.get("agent_id"),
                        "agent_version": ag.get("version"),
                        "modes": list(dev.get("modes") or []),
                        "capabilities": list(dev.get("capabilities") or []),
                        "model": dev.get("model"),
                        "brand": dev.get("brand"),
                        "os_version": dev.get("os_version"),
                    },
                ))
        return out

    def _call(self, device_id: str, method: str, params: dict[str, Any] | None = None,
              timeout: float | None = None) -> Any:
        try:
            return self.registry.call_device_sync(
                device_id, method, params or {},
                timeout=timeout if timeout is not None else _TIMEOUTS.get(method, 30.0),
            )
        except AgentError as exc:
            raise DriverError(str(exc)) from exc

    def observe(self, device_id: str) -> Observation:
        res = self._call(device_id, "device.observe")
        if not isinstance(res, dict):
            raise DriverError(f"agent device.observe 返回格式错误: {type(res).__name__}")
        return Observation(
            device_id=device_id,
            screen_text=str(res.get("screen_text") or ""),
            nodes=list(res.get("nodes") or []),
            shot_path=None,
            width=res.get("width") or res.get("viewport", {}).get("width"),
            height=res.get("height") or res.get("viewport", {}).get("height"),
        )

    @staticmethod
    def _decode_image(res: Any) -> tuple[bytes, str]:
        if not isinstance(res, dict):
            raise DriverError("agent screenshot 返回格式错误")
        b64 = res.get("data_b64") or res.get("b64") or res.get("image")
        if not b64:
            raise DriverError("agent screenshot 响应缺少 data_b64")
        try:
            raw = base64.b64decode(b64)
        except Exception as exc:  # noqa: BLE001
            raise DriverError(f"agent screenshot base64 解码失败: {exc}") from exc
        if raw.startswith(b"\x89PNG"):
            fmt = "png"
        elif raw.startswith(b"\xff\xd8"):
            fmt = "jpeg"
        else:
            fmt = str(res.get("format") or "unknown").lower()
        return raw, fmt

    def screenshot(self, device_id: str) -> bytes:
        raw, fmt = self._decode_image(self._call(device_id, "device.screenshot", {"format": "png"}))
        if fmt == "png" or raw.startswith(b"\x89PNG"):
            return raw
        from PIL import Image

        img = Image.open(io.BytesIO(raw)).convert("RGB")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()

    def screenshot_jpeg(self, device_id: str, quality: int = 60) -> bytes:
        # 优先用 Agent 二进制帧流（H.264 解码 / JPEG 直推）的最新帧，避免每帧走大 base64 RPC
        stream_frame = getattr(self.registry, "stream_frame", None)
        if callable(stream_frame):
            frame = stream_frame(device_id)
            if frame:
                return bytes(frame)
        # 静态画面时 Agent 编码器不出新帧（3s 后流帧过期），RPC 兜底做 1s 缓存避免 FramePump 15fps 打爆 base64
        now = time.time()
        cached = self._shot_cache.get(device_id)
        if cached is not None and now - cached[0] < 1.0:
            return cached[1]
        raw, fmt = self._decode_image(self._call(device_id, "device.screenshot", {"format": "jpeg"}))
        if fmt == "jpeg" or raw.startswith(b"\xff\xd8"):
            out = raw
        else:
            from phonectl.stream import to_jpeg

            out = to_jpeg(raw, quality)
        self._shot_cache[device_id] = (now, out)
        return out

    def tap(self, device_id: str, x: float, y: float, *, norm: bool = True) -> None:
        self._call(device_id, "ui.tap", {"x": x, "y": y, "norm": norm})

    def swipe(self, device_id: str, x1: float, y1: float, x2: float, y2: float,
              duration_ms: int = 300, *, norm: bool = True) -> None:
        self._call(device_id, "ui.swipe", {"x1": x1, "y1": y1, "x2": x2, "y2": y2,
                                           "duration_ms": duration_ms, "norm": norm})

    def type_text(self, device_id: str, text: str) -> None:
        self._call(device_id, "ui.text", {"text": text})

    def press(self, device_id: str, key: str) -> None:
        self._call(device_id, "ui.press", {"key": key})

    def launch(self, device_id: str, bundle: str) -> None:
        self._call(device_id, "app.launch", {"bundle": bundle})

    def screen_size(self, device_id: str) -> tuple[int, int]:
        res = self._call(device_id, "device.screen_size")
        if isinstance(res, dict):
            return int(res.get("width") or 0), int(res.get("height") or 0)
        if isinstance(res, (list, tuple)) and len(res) >= 2:
            return int(res[0]), int(res[1])
        raise DriverError(f"agent device.screen_size 返回格式错误: {res!r}")

    def repair(self, device_id: str | None = None, *, rebuild: bool = False) -> bool:
        did = device_id
        if not did:
            devs = self.list_devices()
            if not devs:
                return False
            did = devs[0].id
        try:
            res = self._call(did, "device.repair", {"rebuild": rebuild})
        except DriverError:
            return False
        if isinstance(res, dict):
            return bool(res.get("ok", True))
        return bool(res)
