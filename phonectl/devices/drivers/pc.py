"""PC（macOS）自动化驱动（M23）。

实现方式：AppleScript/JXA + `screencapture`（不依赖第三方库）。
  启用：export PHONECTL_PC_DRIVER=1
  phonectl devices   # 看到 pc-main

权限要求（macOS）：
- 截屏：系统设置 → 隐私与安全性 → 屏幕录制（给终端/Hermes）
- 鼠标/键盘注入：隐私与安全性 → 辅助功能
未授权时不会静默点击，直接抛 DriverError 并给出授权提示。

限制：observe 仅返回屏幕尺寸（无可访问性节点/文本；文本定位请配合 OCR 感知链）；
swipe 暂不支持；Windows UI Automation 未实现。
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable

from phonectl.devices.drivers.base import DriverError
from phonectl.models import Device, Observation

_BOUNDS_JS = (
    'ObjC.import("AppKit");'
    'const f=$.NSScreen.mainScreen.frame;'
    'JSON.stringify({x:f.origin.x,y:f.origin.y,w:f.size.width,h:f.size.height})'
)


def _js_click(x: float, y: float) -> str:
    # 左键 down(1)+up(2)，CGEventCreateMouseEvent + CGEventPost
    return (
        'ObjC.import("CoreGraphics");'
        f'const p={{x:{x},y:{y}}};'
        'const d=$.CGEventCreateMouseEvent(null,1,p,0);'
        'const u=$.CGEventCreateMouseEvent(null,2,p,0);'
        '$.CGEventPost(0,d);delay(0.03);$.CGEventPost(0,u);'
    )


def _js_drag(x1: float, y1: float, x2: float, y2: float) -> str:
    return (
        'ObjC.import("CoreGraphics");'
        f'const a={{x:{x1},y:{y1}}}, b={{x:{x2},y:{y2}}};'
        '$.CGEventPost(0,$.CGEventCreateMouseEvent(null,1,a,0));'
        'for(let i=1;i<=8;i++){const t=i/8;'
        '$.CGEventPost(0,$.CGEventCreateMouseEvent(null,6,{x:a.x+(b.x-a.x)*t,y:a.y+(b.y-a.y)*t},0));delay(0.01);}'
        '$.CGEventPost(0,$.CGEventCreateMouseEvent(null,2,b,0));'
    )


def _js_type(text: str) -> str:
    # 通过剪贴板 + Cmd+V 能输入中文/emoji，避免 keystroke 编码问题
    return (
        'ObjC.import("AppKit");'
        f'const pb=$.NSPasteboard.generalPasteboard;pb.clearContents;'
        f'pb.setStringForType($({json.dumps(text)}),$.NSPasteboardTypeString);'
        'const se=Application("System Events");se.keystroke("v",{using:"command down"});'
    )


def _js_keycode(code: int) -> str:
    return f'const se=Application("System Events");se.keyCode({code});'


class PcDriver:
    platform = "pc"

    def __init__(self, *, runner: Callable[[list[str]], str] | None = None,
                 device_id: str = "pc-main", screen_recording_check: bool = False):
        self.device_id = device_id
        self._runner = runner or self._default_runner
        self._size: tuple[int, int] | None = None

    @staticmethod
    def _default_runner(cmd: list[str]) -> str:
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        except Exception as exc:  # noqa: BLE001
            raise DriverError(f"PC 命令执行失败: {type(exc).__name__}: {exc}") from exc
        if r.returncode != 0:
            raise DriverError(f"PC 命令失败({r.returncode}): {r.stderr.strip()[:300]}")
        return r.stdout

    def _osascript(self, js: str) -> str:
        return self._runner(["osascript", "-l", "JavaScript", "-e", js])

    def _exec(self, args: list[str]) -> str:
        return self._runner(args)

    # ---- Driver 接口 ----
    def list_devices(self) -> list[Device]:
        try:
            w, h = self.screen_size(self.device_id)
        except DriverError:
            w, h = 0, 0
        return [Device(id=self.device_id, platform="pc", name=socket.gethostname() or "PC",
                       state="ready" if w > 0 else "offline",
                       meta={"width": w, "height": h, "os": "macos"})]

    def screen_size(self, device_id: str) -> tuple[int, int]:
        if device_id != self.device_id:
            raise DriverError(f"未知 PC 设备: {device_id}")
        if self._size is not None:
            return self._size
        out = self._osascript(_BOUNDS_JS).strip()
        try:
            data = json.loads(out)
            w, h = int(float(data["w"])), int(float(data["h"]))
        except Exception as exc:  # noqa: BLE001
            raise DriverError(f"无法获取屏幕尺寸: {out[:200]}") from exc
        if w <= 0 or h <= 0:
            raise DriverError("屏幕尺寸无效")
        self._size = (w, h)
        return self._size

    def screenshot(self, device_id: str) -> bytes:
        self._check_device(device_id)
        if not shutil.which("screencapture"):
            raise DriverError("缺少 screencapture 命令（仅支持 macOS）")
        with tempfile.TemporaryDirectory(prefix="phonectl-pc-") as td:
            p = Path(td) / "shot.png"
            try:
                self._exec(["screencapture", "-x", "-t", "png", str(p)])
            except DriverError as exc:
                raise DriverError(
                    "PC 截屏失败：请到 系统设置 → 隐私与安全性 → 屏幕录制 授权终端/Hermes 后重试"
                ) from exc
            if not p.exists():
                raise DriverError("PC 截屏未生成文件（可能缺少屏幕录制权限）")
            return p.read_bytes()

    def screenshot_jpeg(self, device_id: str, quality: int = 60) -> bytes:
        from phonectl.stream import to_jpeg

        return to_jpeg(self.screenshot(device_id), quality)

    def observe(self, device_id: str) -> Observation:
        self._check_device(device_id)
        w, h = self.screen_size(device_id)
        # 无可用无障碍节点；返回屏幕尺寸，文本/元素定位依赖 OCR/视觉链
        return Observation(device_id=device_id, screen_text="", nodes=[], shot_path=None,
                           width=w, height=h)

    def _check_device(self, device_id: str) -> None:
        if device_id != self.device_id:
            raise DriverError(f"未知 PC 设备: {device_id}")

    def _px(self, device_id: str, x: float, y: float, norm: bool) -> tuple[float, float]:
        self._check_device(device_id)
        if not norm:
            return x, y
        w, h = self.screen_size(device_id)
        return x * w, y * h

    def tap(self, device_id: str, x: float, y: float, *, norm: bool = True) -> None:
        px, py = self._px(device_id, x, y, norm)
        try:
            self._osascript(_js_click(round(px, 1), round(py, 1)))
        except DriverError as exc:
            raise DriverError(
                "PC 点击失败：请到 系统设置 → 隐私与安全性 → 辅助功能 授权终端/Hermes 后重试"
            ) from exc

    def swipe(self, device_id: str, x1: float, y1: float, x2: float, y2: float,
              duration_ms: int = 300, *, norm: bool = True) -> None:
        ax, ay = self._px(device_id, x1, y1, norm)
        bx, by = self._px(device_id, x2, y2, norm)
        try:
            self._osascript(_js_drag(round(ax, 1), round(ay, 1), round(bx, 1), round(by, 1)))
        except DriverError as exc:
            raise DriverError("PC 拖拽失败：需要 辅助功能 权限") from exc

    def type_text(self, device_id: str, text: str) -> None:
        self._check_device(device_id)
        try:
            self._osascript(_js_type(str(text)))
        except DriverError as exc:
            raise DriverError("PC 输入失败：需要 辅助功能 权限") from exc

    def press(self, device_id: str, key: str) -> None:
        self._check_device(device_id)
        k = (key or "").lower()
        codes = {"enter": 36, "return": 36, "tab": 48, "space": 49, "escape": 53, "esc": 53,
                 "backspace": 51, "delete": 51, "up": 126, "down": 125, "left": 123, "right": 124}
        if k not in codes:
            raise DriverError(f"PC 驱动不支持按键: {key}（可用: {', '.join(sorted(codes))}）")
        self._osascript(_js_keycode(codes[k]))

    def launch(self, device_id: str, bundle: str) -> None:
        self._check_device(device_id)
        # bundle 可传 app 名或路径；用 open -a / open
        arg = str(bundle or "").strip()
        if not arg:
            raise DriverError("PC launch 需要应用名或路径")
        self._exec(["open", "-a", arg] if not arg.startswith("/") else ["open", arg])

    def repair(self, device_id: str | None = None, *, rebuild: bool = False) -> bool:
        self._size = None
        try:
            self.screen_size(self.device_id)
            return True
        except DriverError:
            return False
