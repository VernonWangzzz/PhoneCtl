"""CoreDevice HID 传输适配器（模式 C：无板卡 USB HID，iOS 17+ CoreDevice）。

实测（2026-12-24）：
- 设备 A iPhone 16 Pro（iOS 27.3）：status/screenshot/OCR/Home/tap/swipe/ASCII type_text 全部通过；
- 设备 B 的 iPhone 12（iOS 26.2.1）：status/screenshot/OCR/Home/tap/swipe 通过；`type_text`
  （universal-hid-service type，依赖 screen streaming）要求 iOS 27+，iOS 26 上会返回明确错误。
默认 backend 通过 `pymobiledevice3 developer core-device ...` CLI 调用；测试可注入 FakeBackend。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import Any

from phonectl.devices.coredevice_ddi import clean_detail, run_pmd3_with_ddi_retry


class CoreDeviceHidError(RuntimeError):
    pass


class CoreDeviceBackend:
    """backend 接口（真实 pymobiledevice3 实现或测试 Fake 实现）。"""

    def open(self) -> None: ...

    def close(self) -> None: ...

    def status_info(self) -> dict[str, Any]: ...

    def tap(self, x: int, y: int) -> None: ...

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int) -> None: ...

    def touch(self, action: str, x: int, y: int) -> None: ...

    def press(self, key: str) -> None: ...

    def type_text(self, text: str) -> None: ...


class _DefaultPymobileBackend(CoreDeviceBackend):
    """通过 `python -m pymobiledevice3 developer core-device ...` CLI 调用 CoreDevice HID。

    pymobiledevice3 11.83+ 的 core-device hid tap/drag/button（Indigo，无需 media stream）
    与 universal-hid-service type/key 已实测可用（设备 A iOS 27.3）；子进程方式隔离依赖/隧道细节。
    """

    _BUTTONS = {"home": "home", "lock": "lock", "volumeup": "volume-up",
                "volumedown": "volume-down", "mute": "mute", "siri": "siri"}

    def __init__(self, udid: str, config: dict[str, Any] | None = None,
                 runner: Any = None):
        self.udid = str(udid)
        self.config = dict(config or {})
        self._runner = runner
        self._info: dict[str, Any] | None = None
        self._screen: tuple[int, int] = (int(self.config.get("screen_w") or 1170),
                                         int(self.config.get("screen_h") or 2532))

    def _import(self) -> Any:
        try:
            import pymobiledevice3  # type: ignore[import-not-found]  # noqa: F401
        except Exception as exc:  # noqa: BLE001
            raise CoreDeviceHidError(
                "missing_dependency: 需要 pymobiledevice3（pip install '.[ios-hid]'）"
            ) from exc
        return pymobiledevice3

    def _exec(self, args: list[str], timeout: float) -> tuple[int, str, str]:
        env = dict(os.environ)
        env.pop("PYTHONPATH", None)
        env["PYMOBILEDEVICE3_UDID"] = self.udid
        from phonectl import pmd3

        cmd = pmd3.cmd(list(args))
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
        except subprocess.TimeoutExpired as exc:
            raise CoreDeviceHidError(f"coredevice_timeout: {args[:4]}") from exc
        return p.returncode, p.stdout or "", p.stderr or ""

    def _run(self, args: list[str], timeout: float = 90.0) -> str:
        if self._runner is not None:
            return str(self._runner(args, timeout))
        self._import()
        rc, out, err = run_pmd3_with_ddi_retry(args, udid=self.udid, timeout=timeout,
                                               exec_fn=self._exec)
        if rc != 0:
            raise CoreDeviceHidError(f"coredevice_error({rc}): {clean_detail(err or out)}")
        return out

    def _fetch_info(self) -> dict[str, Any]:
        if self._info is not None:
            return self._info
        out = self._run(["developer", "core-device", "get-device-info"])
        try:
            data = json.loads(out)
        except Exception as exc:  # noqa: BLE001
            raise CoreDeviceHidError(f"coredevice_info_parse: {exc}") from exc
        info: dict[str, Any] = {}
        try:
            displays = (data.get("displayInfo") or {}).get("displays") or []
            for disp in displays:
                b = disp.get("bounds") if isinstance(disp, dict) else None
                if isinstance(b, list) and len(b) >= 2 and isinstance(b[1], list) and len(b[1]) >= 2:
                    w, h = int(float(b[1][0])), int(float(b[1][1]))
                    if w > 0 and h > 0:
                        info["screen"] = [w, h]
                        self._screen = (w, h)
                        break
        except Exception:  # noqa: BLE001
            pass
        if "screen" not in info:
            info["screen"] = list(self._screen)
        # os 版本从 usbmux list 取（失败不影响）
        try:
            raw = self._run(["usbmux", "list"], timeout=15.0)
            devs = json.loads(raw)
            if isinstance(devs, list):
                for d in devs:
                    if isinstance(d, dict) and (d.get("UniqueDeviceID") == self.udid or d.get("Identifier") == self.udid):
                        if d.get("ProductVersion"):
                            info["ios_version"] = str(d["ProductVersion"])
                        break
        except Exception:  # noqa: BLE001
            pass
        self._info = info
        return info

    def open(self) -> None:
        self._fetch_info()

    def close(self) -> None:
        self._info = None

    def status_info(self) -> dict[str, Any]:
        return dict(self._fetch_info())

    def _norm(self, x: int, y: int) -> tuple[float, float]:
        sw, sh = self._screen
        return (max(0.0, min(1.0, float(x) / max(1, sw))),
                max(0.0, min(1.0, float(y) / max(1, sh))))

    def tap(self, x: int, y: int) -> None:
        nx, ny = self._norm(x, y)
        self._run(["developer", "core-device", "hid", "tap", f"{nx:.6f}", f"{ny:.6f}", "--hold", "0.05"])

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int) -> None:
        nx1, ny1 = self._norm(x1, y1)
        nx2, ny2 = self._norm(x2, y2)
        dur = max(0.1, float(duration_ms) / 1000.0)
        self._run(["developer", "core-device", "hid", "drag", f"{nx1:.6f}", f"{ny1:.6f}",
                   f"{nx2:.6f}", f"{ny2:.6f}", "--steps", "20", "--duration", f"{dur:.3f}"])

    def touch(self, action: str, x: int, y: int) -> None:
        raise CoreDeviceHidError("coredevice_touch_unsupported: 请使用 tap/swipe 命令")

    def press(self, key: str) -> None:
        name = self._BUTTONS.get(str(key).lower())
        if not name:
            raise CoreDeviceHidError(f"coredevice_button_unsupported: {key}")
        self._run(["developer", "core-device", "hid", "button", name])

    def type_text(self, text: str) -> None:
        info = self._fetch_info()
        ios = str(info.get("ios_version") or "").strip()
        if ios:
            try:
                major = int(ios.split(".", 1)[0])
            except ValueError:
                major = 0
            if major and major < 27:
                raise CoreDeviceHidError(
                    f"coredevice_type_unsupported: universal-hid-service type 需要 iOS 27+（当前 {ios}）"
                )
        self._run(["developer", "core-device", "universal-hid-service", "type", str(text)])


class CoreDeviceHidTransport:
    def __init__(self, udid: str, *, config: dict[str, Any] | None = None,
                 backend: CoreDeviceBackend | None = None,
                 pointer_screen: tuple[int, int] = (1170, 2532)):
        self.udid = str(udid)
        self.config = dict(config or {})
        self._backend = backend
        self._opened = False
        self._screen = pointer_screen
        self.last_error: str | None = None

    def _b(self) -> CoreDeviceBackend:
        if self._backend is None:
            self._backend = _DefaultPymobileBackend(self.udid, self.config)
        return self._backend

    def connect(self) -> None:
        self._ensure_open()

    def _ensure_open(self) -> None:
        if self._opened:
            return
        self._b().open()
        self._opened = True

    def close(self) -> None:
        b = self._backend
        self._opened = False
        if b is not None:
            try:
                b.close()
            except Exception:  # noqa: BLE001
                pass

    def _err(self, res_error: str) -> dict[str, Any]:
        self.last_error = res_error
        return {"ok": False, "error": res_error}

    def status(self, timeout: float | None = None) -> dict[str, Any]:
        try:
            self._ensure_open()
            info = self._b().status_info() or {}
            self.last_error = None
            scr = info.get("screen")
            if isinstance(scr, (list, tuple)) and len(scr) == 2:
                self._screen = (int(scr[0]), int(scr[1]))
            return {
                "ok": True, "firmware": "pymobiledevice3-coredevice",
                "version": info.get("version"),
                "mode": "coredevice", "pointer": "absolute", "connected": True,
                "ios_version": info.get("ios_version"), "experimental": True,
                "screen_w": self._screen[0], "screen_h": self._screen[1],
                "udid": self.udid,
            }
        except Exception as exc:  # noqa: BLE001
            return self._err(str(exc))

    def call(self, cmd: dict[str, Any], timeout: float | None = None) -> dict[str, Any]:
        name = str(cmd.get("cmd") or "")
        if name == "status":
            return self.status(timeout=timeout)
        try:
            if name == "session":
                if str(cmd.get("op") or "start") == "stop":
                    self.close()
                else:
                    self._ensure_open()
                return {"ok": True}
            if name == "config":
                sw, sh = cmd.get("screen_w"), cmd.get("screen_h")
                if sw is not None and sh is not None:
                    self._screen = (int(sw), int(sh))
                return {"ok": True}
            self._ensure_open()
            b = self._b()
            if name == "tap":
                b.tap(int(cmd.get("x", 0)), int(cmd.get("y", 0)))
            elif name == "swipe":
                b.swipe(int(cmd.get("x1", 0)), int(cmd.get("y1", 0)),
                        int(cmd.get("x2", 0)), int(cmd.get("y2", 0)), int(cmd.get("ms", 300)))
            elif name == "touch":
                act = str(cmd.get("action") or "").lower()
                if act not in ("down", "move", "up"):
                    return self._err(f"unknown_touch_action: {act}")
                b.touch(act, int(cmd.get("x", 0)), int(cmd.get("y", 0)))
            elif name == "key":
                if cmd.get("system"):
                    b.press(str(cmd["system"]))
                else:
                    return self._err("coredevice_key_unsupported: 仅支持系统键，字符组合键待 backend 支持")
            elif name == "text":
                b.type_text(str(cmd.get("text") or ""))
            elif name == "clipboard":
                fn = getattr(b, "paste_text", None) or getattr(b, "set_clipboard", None)
                if fn is None:
                    return self._err("coredevice_clipboard_unsupported: backend 未实现剪贴板粘贴")
                fn(str(cmd.get("text") or ""))
            else:
                return self._err(f"unknown_cmd: {name}")
            self.last_error = None
            return {"ok": True}
        except Exception as exc:  # noqa: BLE001
            return self._err(str(exc))
