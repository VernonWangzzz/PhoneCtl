"""HidDriver：无 WDA/无签名 iOS 设备驱动（BLE HID 控制 + 独立画面采集）。

能力：screenshot/screenshot_jpeg/observe(OCR, nodes=[])/tap/swipe/type_text/press/screen_size。
无节点树：launch(bundle) 等节点/应用能力强依赖 WDA，明确报错不假装支持。
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Callable

from phonectl.config import Config
from phonectl.devices.capture import CaptureError, CaptureSource, validate_image
from phonectl.devices.drivers.base import DriverError
from phonectl.devices.hid_calibration import CalibrationStore, HidCalibration
from phonectl.models import Device, Observation


class HidDriver:
    platform = "ios"
    has_tree = False

    def __init__(self, cfg: Config | None = None, *, transports: dict[str, Any] | None = None,
                 captures: dict[str, CaptureSource] | None = None,
                 devices: dict[str, Device] | None = None,
                 calibration_store: CalibrationStore | None = None,
                 ocr_fn: Callable[[bytes], str] | None = None):
        self.cfg = cfg
        self._transports: dict[str, Any] = dict(transports or {})
        self._captures: dict[str, CaptureSource] = dict(captures or {})
        self._devices: dict[str, Device] = dict(devices or {})
        self._cal = calibration_store
        self._ocr_fn = ocr_fn
        self._errors: dict[str, str] = {}
        self._transport_info: dict[str, dict[str, Any]] = {}

    # ---- 设备注册/查询 ----
    def register_device(self, device_id: str, *, transport: Any, capture: CaptureSource,
                        name: str | None = None, meta: dict[str, Any] | None = None) -> None:
        self._transports[device_id] = transport
        self._captures[device_id] = capture
        self._devices[device_id] = Device(
            id=device_id, platform="ios", name=name or device_id, state="ready",
            meta={"hid": True, "tree": False, **(meta or {})},
        )

    def list_devices(self) -> list[Device]:
        return list(self._devices.values())

    def refresh_status(self, device_id: str, timeout: float | None = None) -> dict[str, Any]:
        """查询板卡/传输 status，缓存 mode/pointer/connected 到设备 meta（供设备墙/CLI）。"""
        tr = self._transport(device_id)
        try:
            if hasattr(tr, "status"):
                try:
                    res = tr.status(timeout=timeout)
                except TypeError:
                    res = tr.status()
            else:
                res = tr.call({"cmd": "status"}, timeout=timeout)
        except Exception as exc:  # noqa: BLE001
            res = {"ok": False, "error": f"transport_error: {type(exc).__name__}: {exc}"}
        if not isinstance(res, dict) or not res.get("ok"):
            msg = res.get("error") if isinstance(res, dict) else "bad_response"
            self._errors[device_id] = f"HID status 失败: {msg}"
            self._transport_info[device_id] = {"ok": False, "error": str(msg)}
            return res if isinstance(res, dict) else {"ok": False, "error": "bad_response"}
        self._errors.pop(device_id, None)
        info = {
            "ok": True,
            "firmware": res.get("firmware"),
            "version": res.get("version"),
            "mode": res.get("mode"),
            "pointer": res.get("pointer"),
            "connected": res.get("connected"),
            "screen_w": res.get("screen_w"),
            "screen_h": res.get("screen_h"),
        }
        self._transport_info[device_id] = info
        dev = self._devices.get(device_id)
        if dev is not None:
            dev.meta["hid_status"] = info
            if res.get("mode"):
                dev.meta.setdefault("control", res.get("mode"))
            if res.get("pointer"):
                dev.meta.setdefault("pointer", res.get("pointer"))
        return res

    def device_flags(self, device_id: str) -> tuple[bool, bool]:
        return (device_id in self._errors, False)

    @property
    def needs_repair(self) -> bool:
        return bool(self._errors)

    @property
    def locked(self) -> bool:
        return False

    def _transport(self, device_id: str) -> Any:
        t = self._transports.get(device_id)
        if t is None:
            raise DriverError(f"HID 未配置设备: {device_id}")
        return t

    def _capture(self, device_id: str) -> CaptureSource:
        c = self._captures.get(device_id)
        if c is None:
            raise DriverError(f"HID 设备没有画面采集源: {device_id}")
        return c

    def _calibration(self, device_id: str) -> HidCalibration:
        if device_id not in self._transports:
            raise DriverError(f"HID 未配置设备: {device_id}")
        if self._cal is not None:
            return self._cal.get_or_raise(device_id)
        raise DriverError(f"设备 {device_id} 未配置 HID 校准存储（运行 phonectl hid calib）")

    def _check(self, res: Any, what: str) -> dict[str, Any]:
        if not isinstance(res, dict):
            raise DriverError(f"HID {what} 返回格式错误: {type(res).__name__}")
        if not res.get("ok"):
            err = res.get("error") or res.get("detail") or "unknown"
            raise DriverError(f"HID {what} 失败: {err}")
        return res

    def _call(self, device_id: str, cmd: dict[str, Any], what: str) -> dict[str, Any]:
        try:
            res = self._transport(device_id).call(cmd)
        except DriverError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise DriverError(f"HID {what} 传输失败: {type(exc).__name__}: {exc}") from exc
        try:
            out = self._check(res, what)
            self._errors.pop(device_id, None)
            return out
        except DriverError as exc:
            self._errors[device_id] = str(exc)
            raise

    # ---- 画面 ----
    def screenshot_jpeg(self, device_id: str, quality: int = 60) -> bytes:
        try:
            raw = self._capture(device_id).frame_jpeg(quality=quality)
            return validate_image(raw)
        except CaptureError as exc:
            self._errors[device_id] = str(exc)
            raise DriverError(f"HID 截图失败: {exc}") from exc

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

    def observe(self, device_id: str) -> Observation:
        shot = self.screenshot(device_id)
        try:
            w, h = self.screen_size(device_id)
        except DriverError:
            w, h = None, None
        return Observation(device_id=device_id, screen_text=self._ocr(shot), nodes=[],
                           shot_path=None, width=w, height=h)

    def screen_size(self, device_id: str) -> tuple[int, int]:
        cal = self._calibration(device_id)
        return cal.screen_w, cal.screen_h

    # ---- 动作 ----
    def _pixel(self, device_id: str, x: float, y: float, norm: bool) -> tuple[int, int]:
        cal = self._calibration(device_id)
        if norm:
            return cal.to_pixel(x, y)
        return int(round(x)), int(round(y))

    def tap(self, device_id: str, x: float, y: float, *, norm: bool = True) -> None:
        cal = self._calibration(device_id)
        px, py = self._pixel(device_id, x, y, norm)
        if not (0 <= px < cal.screen_w and 0 <= py < cal.screen_h):
            raise DriverError(f"点按越界 ({px},{py}) 不在 0..{cal.screen_w}×0..{cal.screen_h}")
        self._call(device_id, {"cmd": "tap", "x": px, "y": py, "ms": cal.click_settle_ms}, "tap")
        if cal.click_settle_ms > 0:
            time.sleep(cal.click_settle_ms / 1000.0)

    def swipe(self, device_id: str, x1: float, y1: float, x2: float, y2: float,
              duration_ms: int = 300, *, norm: bool = True) -> None:
        cal = self._calibration(device_id)
        px1, py1 = self._pixel(device_id, x1, y1, norm)
        px2, py2 = self._pixel(device_id, x2, y2, norm)
        self._call(device_id, {"cmd": "swipe", "x1": px1, "y1": py1, "x2": px2, "y2": py2,
                               "ms": int(duration_ms)}, "swipe")

    def type_text(self, device_id: str, text: str) -> None:
        s = str(text or "")
        if not s:
            return
        if all(32 <= ord(c) < 127 for c in s):
            self._call(device_id, {"cmd": "text", "text": s}, "type_text")
            return
        # BLE 键盘仅 ASCII；中文/emoji 走手机剪贴板粘贴（固件需支持 clipboard 命令）
        self._call(device_id, {"cmd": "clipboard", "op": "paste", "text": s}, "type_text_clipboard")

    def press(self, device_id: str, key: str) -> None:
        k = str(key or "").lower()
        if k == "home":
            self._call(device_id, {"cmd": "key", "system": "home"}, "home")
        elif k == "back":
            # iOS 无系统 back 键：沿用 WDA 驱动思路，左边缘右滑返回
            self.swipe(device_id, 0.01, 0.5, 0.5, 0.5, 300)
        elif k in ("volumeup", "volumedown", "mute"):
            self._call(device_id, {"cmd": "key", "system": k}, k)
        elif k == "lock":
            self._call(device_id, {"cmd": "key", "system": "lock"}, "lock")
        else:
            raise DriverError(f"HID 未知按键: {key}")

    def launch(self, device_id: str, bundle: str) -> None:
        raise DriverError(
            "HID 驱动没有无障碍/LaunchServices 通道，不支持按 bundle 启动 App（"
            "可用 press('home') + 桌面坐标或 Spotlight 流程替代）"
        )

    def repair(self, rebuild: bool = False, device_id: str = "") -> bool:
        """重连串口/采集源（HID 无 WDA 重签概念；rebuild 参数仅为接口兼容忽略）。"""
        targets = [device_id] if device_id else list(self._transports)
        ok = True
        for did in targets:
            tr = self._transports.get(did)
            if tr is not None:
                try:
                    if hasattr(tr, "close"):
                        tr.close()
                    if hasattr(tr, "connect"):
                        tr.connect()
                    res = tr.call({"cmd": "status"}) if hasattr(tr, "call") else {"ok": True}
                    if not (isinstance(res, dict) and res.get("ok")):
                        ok = False
                        self._errors[did] = f"HID 状态检查失败: {res}"
                    else:
                        self._errors.pop(did, None)
                except Exception as exc:  # noqa: BLE001
                    ok = False
                    self._errors[did] = f"HID 重连失败: {exc}"
            cap = self._captures.get(did)
            if cap is not None and hasattr(cap, "close"):
                try:
                    cap.close()
                except Exception:  # noqa: BLE001
                    pass
        return ok

    def close(self) -> None:
        for c in list(self._captures.values()):
            try:
                c.close()
            except Exception:  # noqa: BLE001
                pass


def calibration_root(cfg: Config | None, data_root: Path | str | None = None) -> CalibrationStore:
    root = Path(data_root) if data_root is not None else (Path(cfg.data_root) / "hid" if cfg else Path("hid"))
    return CalibrationStore(root)
