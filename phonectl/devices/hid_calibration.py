"""HID 指针校准：归一化坐标 → 设备像素坐标（线性 scale/offset），按 udid 持久化。"""
from __future__ import annotations

import json
import math
import os
import stat
import tempfile
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Any

from phonectl.devices.drivers.base import DriverError


@dataclass
class HidCalibration:
    screen_w: int
    screen_h: int
    offset_x: float = 0.0
    offset_y: float = 0.0
    scale_x: float = 1.0
    scale_y: float = 1.0
    pointer_settle_ms: int = 0
    click_settle_ms: int = 0
    rotation: int = 0

    def __post_init__(self) -> None:
        if int(self.screen_w) <= 0 or int(self.screen_h) <= 0:
            raise DriverError("HID 校准 screen_w/screen_h 必须为正整数")
        for name in ("offset_x", "offset_y", "scale_x", "scale_y"):
            val = float(getattr(self, name))
            if not math.isfinite(val):
                raise DriverError(f"HID 校准 {name} 必须是有限数值")
            setattr(self, name, val)
        if self.scale_x <= 0 or self.scale_y <= 0:
            raise DriverError("HID 校准 scale_x/scale_y 必须大于 0")
        if int(self.pointer_settle_ms) < 0 or int(self.click_settle_ms) < 0:
            raise DriverError("HID 校准 settle 时间不能为负")
        self.screen_w, self.screen_h = int(self.screen_w), int(self.screen_h)
        self.pointer_settle_ms, self.click_settle_ms = int(self.pointer_settle_ms), int(self.click_settle_ms)
        self.rotation = int(self.rotation) % 360

    def to_pixel(self, x: float, y: float) -> tuple[int, int]:
        """归一化 0..1 坐标 → 像素坐标（带校准修正，夹取到屏幕内）。"""
        nx = max(0.0, min(1.0, float(x)))
        ny = max(0.0, min(1.0, float(y)))
        px = round(self.offset_x + nx * self.screen_w * self.scale_x)
        py = round(self.offset_y + ny * self.screen_h * self.scale_y)
        px = max(0, min(self.screen_w - 1, px))
        py = max(0, min(self.screen_h - 1, py))
        return int(px), int(py)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "HidCalibration":
        names = {f.name for f in fields(cls)}
        clean = {k: v for k, v in data.items() if k in names}
        return cls(**clean)


class CalibrationStore:
    def __init__(self, root: Path | str):
        self.root = Path(root)

    def _safe_name(self, udid: str) -> str:
        s = "".join(c if (c.isalnum() or c in "._-") else "_" for c in str(udid or ""))
        if not s or s in (".", ".."):
            raise DriverError(f"非法 HID 设备 id: {udid!r}")
        return s

    def path(self, udid: str) -> Path:
        return self.root / f"{self._safe_name(udid)}.json"

    def load(self, udid: str) -> HidCalibration | None:
        p = self.path(udid)
        if not p.is_file():
            return None
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("not_object")
            return HidCalibration.from_dict(data)
        except Exception as exc:  # noqa: BLE001
            raise DriverError(f"HID 校准文件损坏 {p}: {exc}") from exc

    def get_or_raise(self, udid: str) -> HidCalibration:
        cal = self.load(udid)
        if cal is None:
            raise DriverError(f"设备 {udid} 尚未做 HID 校准（运行 phonectl hid calib --device {udid}）")
        return cal

    def save(self, udid: str, cal: HidCalibration) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.root, stat.S_IRWXU)
        except OSError:
            pass
        p = self.path(udid)
        fd, tmp = tempfile.mkstemp(prefix=".cal.", suffix=".tmp", dir=str(self.root))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(cal.to_dict(), fh, ensure_ascii=False, indent=2)
            try:
                os.chmod(tmp, stat.S_IRUSR | stat.S_IWUSR)
            except OSError:
                pass
            os.replace(tmp, p)
        finally:
            try:
                if os.path.exists(tmp):
                    os.unlink(tmp)
            except OSError:
                pass
        return p

    def delete(self, udid: str) -> bool:
        p = self.path(udid)
        if p.exists():
            p.unlink()
            return True
        return False
