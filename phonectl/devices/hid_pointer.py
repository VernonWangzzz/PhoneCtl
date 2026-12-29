"""HID 指针导航与校准拟合（相对指针模式：BLE HID 辅助触控/相对鼠标）。

协议扩展：
- {"cmd":"move","dx":int,"dy":int} → {"ok":true,"pos":[x,y]}（板卡可省略 pos，主机做死推算）
- {"cmd":"click"} → {"ok":true}（在当前指针位置点击）
"""
from __future__ import annotations

import math
import time
from typing import Any

from phonectl.devices.drivers.base import DriverError
from phonectl.devices.hid_calibration import HidCalibration


def fit_linear(samples: list[tuple[float, float, float, float]], screen_w: int, screen_h: int) -> HidCalibration:
    """由标定样本 (target_norm_x, target_norm_y, observed_norm_x, observed_norm_y) 拟合线性校准。

    模型：observed_norm = intercept + target_norm * scale（x/y 独立最小二乘）。
    至少需要 2 个不同 target 才能确定斜率；否则保持 scale=1 / offset=0。
    """
    if screen_w <= 0 or screen_h <= 0:
        raise DriverError("screen_w/screen_h 必须为正")
    if not samples:
        return HidCalibration(screen_w=screen_w, screen_h=screen_h)

    def _fit(pairs: list[tuple[float, float]]) -> tuple[float, float]:
        if len(pairs) < 2:
            return 1.0, 0.0
        n = len(pairs)
        mx = sum(p[0] for p in pairs) / n
        my = sum(p[1] for p in pairs) / n
        var = sum((p[0] - mx) ** 2 for p in pairs)
        if var < 1e-9:
            return 1.0, 0.0
        cov = sum((p[0] - mx) * (p[1] - my) for p in pairs)
        slope = cov / var
        intercept = my - slope * mx
        if not math.isfinite(slope) or not math.isfinite(intercept) or slope <= 0:
            return 1.0, 0.0
        # 防止异常样本导致极端缩放
        slope = max(0.2, min(5.0, slope))
        return slope, intercept

    xs = [(float(tx), float(ox)) for tx, ty, ox, oy in samples]
    ys = [(float(ty), float(oy)) for tx, ty, ox, oy in samples]
    sx, ix = _fit(xs)
    sy, iy = _fit(ys)
    return HidCalibration(screen_w=screen_w, screen_h=screen_h,
                          scale_x=sx, scale_y=sy,
                          offset_x=ix * screen_w, offset_y=iy * screen_h)


class PointerNavigator:
    """相对指针死推算/板卡回报位置：把归一化目标移到并点击。

    transport.call 返回 {"ok":true,"pos":[x,y]} 时以板卡回报为准；否则按发送增量死推算。
    """

    def __init__(self, transport: Any, device_id: str, calibration: HidCalibration):
        self.transport = transport
        self.device_id = device_id
        self.cal = calibration
        self.pos: tuple[int, int] = (0, 0)

    def _call(self, cmd: dict[str, Any]) -> dict[str, Any]:
        try:
            res = self.transport.call(cmd)
        except Exception as exc:  # noqa: BLE001
            raise DriverError(f"HID pointer 传输失败: {type(exc).__name__}: {exc}") from exc
        if not isinstance(res, dict) or not res.get("ok"):
            err = res.get("error") if isinstance(res, dict) else "bad_response"
            raise DriverError(f"HID pointer 命令失败: {err}")
        p = res.get("pos")
        if isinstance(p, (list, tuple)) and len(p) == 2:
            try:
                self.pos = (max(0, min(self.cal.screen_w - 1, int(p[0]))),
                            max(0, min(self.cal.screen_h - 1, int(p[1]))))
            except Exception:  # noqa: BLE001
                pass
        return res

    def rehome(self, steps: int = 3) -> tuple[int, int]:
        """向屏幕左上角连续移动，贴近 (0,0)。"""
        for _ in range(max(1, int(steps))):
            self._call({"cmd": "move", "dx": -2 * self.cal.screen_w, "dy": -2 * self.cal.screen_h})
            if self.pos == (0, 0):
                break
            if self.cal.pointer_settle_ms > 0:
                time.sleep(self.cal.pointer_settle_ms / 1000.0)
        if self.pos[0] <= 2 and self.pos[1] <= 2:
            self.pos = (0, 0)
        return self.pos

    def move_to(self, x: float, y: float, *, tolerance_px: int = 2, max_steps: int = 60) -> tuple[int, int]:
        tx, ty = self.cal.to_pixel(x, y)
        for _ in range(max_steps):
            dx, dy = tx - self.pos[0], ty - self.pos[1]
            if abs(dx) <= tolerance_px and abs(dy) <= tolerance_px:
                return self.pos
            # 每步限制最大脉冲，降低 iOS 指针加速度过冲
            step_x = max(-240, min(240, dx))
            step_y = max(-240, min(240, dy))
            before = self.pos
            self._call({"cmd": "move", "dx": int(step_x), "dy": int(step_y)})
            if self.pos == before:
                # 板卡未回报 pos：主机死推算
                self.pos = (max(0, min(self.cal.screen_w - 1, before[0] + int(step_x))),
                            max(0, min(self.cal.screen_h - 1, before[1] + int(step_y))))
            if self.cal.pointer_settle_ms > 0:
                time.sleep(self.cal.pointer_settle_ms / 1000.0)
        raise DriverError(f"指针移动未收敛：目标 ({tx},{ty}) 当前 {self.pos}")

    def tap_at(self, x: float, y: float) -> tuple[int, int]:
        pos = self.move_to(x, y)
        self._call({"cmd": "click"})
        return pos
