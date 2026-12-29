"""tests/test_hid_pointer.py — 线性校准拟合与相对指针导航。"""
from __future__ import annotations

import pytest

from phonectl.devices.drivers.base import DriverError
from phonectl.devices.hid_calibration import HidCalibration
from phonectl.devices.hid_pointer import PointerNavigator, fit_linear


def test_fit_linear_recovers_known_transform():
    # observed = 0.1 + 0.8 * target
    samples = [(0.2, 0.2, 0.26, 0.26), (0.5, 0.5, 0.50, 0.50), (0.8, 0.8, 0.74, 0.74)]
    cal = fit_linear(samples, screen_w=1000, screen_h=2000)
    assert cal.scale_x == pytest.approx(0.8, abs=1e-6)
    assert cal.scale_y == pytest.approx(0.8, abs=1e-6)
    assert cal.offset_x == pytest.approx(100.0, abs=1e-6)
    assert cal.offset_y == pytest.approx(200.0, abs=1e-6)
    # 用拟合校准反算 0.5 目标 → 500/1000
    assert cal.to_pixel(0.5, 0.5) == (500, 1000)


def test_fit_linear_handles_empty_and_degenerate():
    c0 = fit_linear([], 100, 200)
    assert c0.scale_x == 1.0 and c0.offset_x == 0.0
    c1 = fit_linear([(0.5, 0.5, 0.6, 0.6), (0.5, 0.5, 0.6, 0.6)], 100, 200)
    assert c1.scale_x == 1.0 and c1.scale_y == 1.0
    with pytest.raises(DriverError):
        fit_linear([], 0, 100)


class FakePointerTransport:
    """模拟带加速度的指针（按需）与位置回报。"""

    def __init__(self, *, report_pos=True, pos=(0, 0), screen_w=1000, screen_h=2000):
        self.report_pos = report_pos
        self.pos = pos
        self.screen_w, self.screen_h = screen_w, screen_h
        self.calls = []

    def call(self, cmd):
        self.calls.append(dict(cmd))
        if cmd["cmd"] == "move":
            dx, dy = int(cmd["dx"]), int(cmd["dy"])
            self.pos = (max(0, min(self.screen_w - 1, self.pos[0] + dx)),
                        max(0, min(self.screen_h - 1, self.pos[1] + dy)))
            return {"ok": True, "pos": list(self.pos)} if self.report_pos else {"ok": True}
        if cmd["cmd"] == "click":
            return {"ok": True, "pos": list(self.pos)}
        return {"ok": True}


def _cal():
    return HidCalibration(screen_w=1000, screen_h=2000, pointer_settle_ms=0, click_settle_ms=0)


def test_navigator_rehome_and_move_to_with_position_feedback():
    tr = FakePointerTransport(pos=(800, 1500))
    nav = PointerNavigator(tr, "UDID-L", _cal())
    nav.pos = (800, 1500)
    assert nav.rehome() == (0, 0)
    assert tr.calls[0]["cmd"] == "move" and tr.calls[0]["dx"] < 0
    assert nav.move_to(0.5, 0.5) == (500, 1000)
    assert tr.calls[-1]["cmd"] == "move"
    assert nav.tap_at(0.25, 0.75) == (250, 1500)
    assert tr.calls[-1]["cmd"] == "click"


def test_navigator_dead_reckoning_without_pos_report():
    tr = FakePointerTransport(report_pos=False)
    nav = PointerNavigator(tr, "UDID-L", _cal())
    assert nav.move_to(0.3, 0.2) == (300, 400)
    assert tr.calls[-1]["cmd"] == "move"


def test_navigator_errors_and_no_progress():
    class Bad:
        def call(self, cmd):
            return {"ok": False, "error": "ble_disconnected"}

    nav = PointerNavigator(Bad(), "UDID-L", _cal())
    with pytest.raises(DriverError, match="ble_disconnected"):
        nav.move_to(0.5, 0.5)

    class Stuck:
        def __init__(self):
            self.n = 0

        def call(self, cmd):
            self.n += 1
            return {"ok": True, "pos": [0, 0]}
    nav2 = PointerNavigator(Stuck(), "UDID-L", _cal())
    nav2.pos = (0, 0)
    with pytest.raises(DriverError, match="未收敛"):
        nav2.move_to(0.5, 0.5, max_steps=3)
