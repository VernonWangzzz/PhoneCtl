"""动作层：坐标换算 + 先定位后动作（定位失败绝不盲点）。"""
from __future__ import annotations

from phonectl.devices.drivers.base import Driver
from phonectl.models import BBox, LocateResult, Observation
from phonectl.perceive.chain import PerceiveChain


def to_px(bbox: BBox, width: int, height: int) -> tuple[int, int]:
    """bbox 中心 → 像素坐标（取整）。"""
    return round(bbox.cx * width), round(bbox.cy * height)


def tap_located(
    driver: Driver,
    chain: PerceiveChain,
    device_id: str,
    target: str,
    *,
    obs: Observation | None = None,
    shot: bytes | None = None,
    by: str = "auto",
) -> LocateResult:
    """定位成功才点按；失败把 LocateError 抛给调用方，不触碰设备。"""
    if obs is None:
        obs = driver.observe(device_id)
    if shot is None:
        try:
            shot = driver.screenshot(device_id)
        except Exception:  # noqa: BLE001
            shot = None
    res = chain.locate(obs, shot, target, by=by)
    driver.tap(device_id, res.bbox.cx, res.bbox.cy)
    return res
