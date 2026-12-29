"""CoreDevice iOS 驱动（WDA 不可用时的无签名兜底：截图/OCR/tap/swipe/press/launch）。

用于 iOS 17+ CoreDevice（实测 设备 A iOS 27.3、设备 B iPhone 12 iOS 26.2.1）：
- screenshot/observe 走 `pymobiledevice3 developer core-device screen-capture`；
- tap/swipe/home 等走 `developer core-device hid`（Indigo，无需 media stream）；
- `type_text` 走 `universal-hid-service type`，仅 iOS 27+ 可用，iOS 26 明确报错；
- 无节点树（has_tree=False），定位依赖 OCR/图色，与 HidDriver 类似。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import Any, Callable

from phonectl.config import Config
from phonectl.devices.capture import CaptureError, validate_image
from phonectl.devices.drivers.base import DriverError
from phonectl.models import Device, Observation


def _usbmux_iphone_devices() -> list[Device]:
    """通过 pymobiledevice3 usbmux list 枚举 USB iPhone（未装依赖时返回空）。"""
    from phonectl import pmd3

    if not pmd3.available():
        return []
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    try:
        p = subprocess.run(pmd3.cmd(["usbmux", "list"]),
                           capture_output=True, text=True, timeout=8, env=env)
    except Exception:  # noqa: BLE001
        return []
    if p.returncode != 0:
        return []
    try:
        rows = json.loads(p.stdout or "[]")
    except Exception:  # noqa: BLE001
        return []
    out: list[Device] = []
    if not isinstance(rows, list):
        return out
    for row in rows:
        if not isinstance(row, dict):
            continue
        udid = str(row.get("UniqueDeviceID") or row.get("Identifier") or "").strip()
        if not udid:
            continue
        product = str(row.get("ProductType") or "")
        if product and not product.startswith("iPhone"):
            continue
        conn = str(row.get("ConnectionType") or "").upper()
        if conn and conn != "USB":
            continue
        out.append(Device(
            id=udid, platform="ios", name=str(row.get("DeviceName") or udid), state="ready",
            meta={"coredevice": True, "ios_version": row.get("ProductVersion"),
                  "transport": "usb"},
        ))
    return out


class CoreDeviceDriver:
    platform = "ios"
    has_tree = False
    # CompositeDriver 用它作为 WDA 不可用时的兜底；显式 HID/WDA 可用时优先。
    fallback = True

    def __init__(self, cfg: Config | None = None, *,
                 lister: Callable[[], list[Device]] | None = None,
                 transport_factory: Callable[[str], Any] | None = None,
                 capture_factory: Callable[[str], Any] | None = None,
                 launcher: Callable[[list[str], float], str] | None = None,
                 ocr_fn: Callable[[bytes], str] | None = None):
        self.cfg = cfg
        self._lister = lister or _usbmux_iphone_devices
        self._transport_factory = transport_factory
        self._capture_factory = capture_factory
        self._launcher = launcher
        self._ocr_fn = ocr_fn
        self._transports: dict[str, Any] = {}
        self._captures: dict[str, Any] = {}
        self._screens: dict[str, tuple[int, int]] = {}

    def list_devices(self) -> list[Device]:
        try:
            return list(self._lister())
        except Exception:  # noqa: BLE001
            return []

    def device_flags(self, device_id: str) -> tuple[bool, bool]:
        return (False, False)

    @property
    def needs_repair(self) -> bool:
        return False

    @property
    def locked(self) -> bool:
        return False

    def _transport(self, device_id: str) -> Any:
        tr = self._transports.get(device_id)
        if tr is None:
            if self._transport_factory is not None:
                tr = self._transport_factory(device_id)
            else:
                from phonectl.devices.coredevice_hid import CoreDeviceHidTransport

                tr = CoreDeviceHidTransport(device_id)
            self._transports[device_id] = tr
        return tr

    def _capture(self, device_id: str) -> Any:
        cap = self._captures.get(device_id)
        if cap is None:
            if self._capture_factory is not None:
                cap = self._capture_factory(device_id)
            else:
                from phonectl.devices.capture_coredevice import CoreDeviceCapture

                cap = CoreDeviceCapture(device_id, timeout=30.0)
            self._captures[device_id] = cap
        return cap

    def _call(self, device_id: str, cmd: dict[str, Any], what: str) -> dict[str, Any]:
        try:
            res = self._transport(device_id).call(cmd)
        except DriverError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise DriverError(f"CoreDevice {what} 传输失败: {type(exc).__name__}: {exc}") from exc
        if not isinstance(res, dict) or not res.get("ok"):
            err = res.get("error") if isinstance(res, dict) else "bad_response"
            raise DriverError(f"CoreDevice {what} 失败: {err}")
        return res

    # ---- 画面 ----
    def screenshot_jpeg(self, device_id: str, quality: int = 60) -> bytes:
        try:
            raw = self._capture(device_id).frame_jpeg(quality=quality)
            return validate_image(raw)
        except CaptureError as exc:
            raise DriverError(f"CoreDevice 截图失败: {exc}") from exc
        except DriverError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise DriverError(f"CoreDevice 截图失败: {type(exc).__name__}: {exc}") from exc

    def screenshot(self, device_id: str) -> bytes:
        return self.screenshot_jpeg(device_id, quality=90)

    def _ocr(self, shot: bytes) -> str:
        if self._ocr_fn is not None:
            return self._ocr_fn(shot)
        try:
            from phonectl.perceive.ocr import recognize

            items = recognize(shot)
            return "\n".join(str(x.get("text") or "") for x in items if x.get("text"))
        except Exception:  # noqa: BLE001
            return ""

    def screen_size(self, device_id: str) -> tuple[int, int]:
        cached = self._screens.get(device_id)
        if cached:
            return cached
        try:
            res = self._transport(device_id).call({"cmd": "status"})
        except Exception as exc:  # noqa: BLE001
            raise DriverError(f"CoreDevice status 失败: {exc}") from exc
        if not isinstance(res, dict) or not res.get("ok"):
            err = res.get("error") if isinstance(res, dict) else "bad_response"
            raise DriverError(f"CoreDevice status 失败: {err}")
        sw, sh = int(res.get("screen_w") or 0), int(res.get("screen_h") or 0)
        if sw <= 0 or sh <= 0:
            raise DriverError(f"CoreDevice 屏幕尺寸非法: {res.get('screen_w')}x{res.get('screen_h')}")
        self._screens[device_id] = (sw, sh)
        return sw, sh

    def observe(self, device_id: str) -> Observation:
        shot = self.screenshot(device_id)
        try:
            w, h = self.screen_size(device_id)
        except DriverError:
            w, h = None, None
        return Observation(device_id=device_id, screen_text=self._ocr(shot), nodes=[],
                           shot_path=None, width=w, height=h)

    # ---- 动作 ----
    def _norm_to_px(self, device_id: str, x: float, y: float, norm: bool) -> tuple[int, int]:
        if not norm:
            return int(round(x)), int(round(y))
        sw, sh = self.screen_size(device_id)
        return int(round(float(x) * sw)), int(round(float(y) * sh))

    def tap(self, device_id: str, x: float, y: float, *, norm: bool = True) -> None:
        px, py = self._norm_to_px(device_id, x, y, norm)
        self._call(device_id, {"cmd": "tap", "x": px, "y": py}, "tap")

    def swipe(self, device_id: str, x1: float, y1: float, x2: float, y2: float,
              duration_ms: int = 300, *, norm: bool = True) -> None:
        px1, py1 = self._norm_to_px(device_id, x1, y1, norm)
        px2, py2 = self._norm_to_px(device_id, x2, y2, norm)
        self._call(device_id, {"cmd": "swipe", "x1": px1, "y1": py1, "x2": px2, "y2": py2,
                               "ms": int(duration_ms)}, "swipe")

    def type_text(self, device_id: str, text: str) -> None:
        s = str(text or "")
        if not s:
            return
        self._call(device_id, {"cmd": "text", "text": s}, "type_text")

    def press(self, device_id: str, key: str) -> None:
        k = str(key or "").lower()
        if k == "back":
            self.swipe(device_id, 0.01, 0.5, 0.5, 0.5, 300)
            return
        if k == "home":
            self._call(device_id, {"cmd": "key", "system": "home"}, "home")
            return
        if k in ("volumeup", "volumedown", "mute", "lock"):
            self._call(device_id, {"cmd": "key", "system": k}, k)
            return
        raise DriverError(f"CoreDevice 未知按键: {key}")

    def launch(self, device_id: str, bundle: str) -> None:
        args = ["developer", "core-device", "launch-application", str(bundle)]
        if self._launcher is not None:
            try:
                self._launcher(args, 30.0)
                return
            except Exception as exc:  # noqa: BLE001
                raise DriverError(f"CoreDevice launch 失败: {exc}") from exc
        env = dict(os.environ)
        env.pop("PYTHONPATH", None)
        env["PYMOBILEDEVICE3_UDID"] = str(device_id)
        from phonectl import pmd3

        try:
            p = subprocess.run(pmd3.cmd(args),
                               capture_output=True, text=True, timeout=30, env=env)
        except Exception as exc:  # noqa: BLE001
            raise DriverError(f"CoreDevice launch 失败: {type(exc).__name__}: {exc}") from exc
        if p.returncode != 0:
            detail = (p.stderr or p.stdout or "").strip().replace("\n", " ")[:300]
            raise DriverError(f"CoreDevice launch 失败({p.returncode}): {detail}")

    def repair(self, rebuild: bool = False, device_id: str = "") -> bool:
        targets = [device_id] if device_id else list(self._captures) + list(self._transports)
        for did in set(targets):
            self._screens.pop(did, None)
            cap = self._captures.pop(did, None)
            tr = self._transports.pop(did, None)
            for obj in (cap, tr):
                if obj is not None:
                    try:
                        obj.close()
                    except Exception:  # noqa: BLE001
                        pass
        return True

    def close(self) -> None:
        self.repair()
