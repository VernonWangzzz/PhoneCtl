from __future__ import annotations

from phonectl.devices.drivers.composite import CompositeDriver
from phonectl.models import Device
from tests.conftest import FakeDriver


def test_composite_lists_and_routes():
    ios = FakeDriver("ios-1")
    android = FakeDriver("and-1")
    android.list_devices = lambda: [Device(id="and-1", platform="android", state="ready", name="Pixel")]
    comp = CompositeDriver([ios, android])
    ids = {d.id for d in comp.list_devices()}
    assert ids == {"ios-1", "and-1"}
    comp.tap("and-1", 0.5, 0.5)
    assert len(android.taps) == 1 and ios.taps == []
    assert comp.screen_size("ios-1") == (402, 874)


def test_composite_unknown_device():
    comp = CompositeDriver([FakeDriver("x")])
    try:
        comp.tap("nope", 0, 0)
    except Exception as exc:  # noqa: BLE001
        assert "未知设备" in str(exc)
        return
    raise AssertionError("should raise")


def test_composite_repair_delegates():
    calls = []

    class RepairingDriver(FakeDriver):
        needs_repair = True

        def repair(self):
            calls.append(self.device_id)
            return True

    a = RepairingDriver("d1")
    b = FakeDriver("d2")
    comp = CompositeDriver([b, a])
    assert comp.repair("d1") is True
    assert calls == ["d1"]


def test_composite_caches_route_no_repeated_list_devices():
    from phonectl.devices.drivers.base import DriverError
    from phonectl.devices.drivers.composite import CompositeDriver
    from tests.conftest import FakeDriver

    class CountingDriver(FakeDriver):
        platform = "android"
        calls = 0

        def list_devices(self):
            CountingDriver.calls += 1
            return super().list_devices()

    drv = CountingDriver(device_id="a1")
    comp = CompositeDriver([drv])
    assert comp.screenshot_jpeg("a1") is not None
    n1 = CountingDriver.calls
    for _ in range(5):
        comp.screenshot_jpeg("a1")
    assert CountingDriver.calls == n1, "路由缓存命中后不应每次 list_devices（devicectl/adb 子进程）"
    import pytest
    with pytest.raises(DriverError):
        comp.screenshot_jpeg("unknown")


def test_composite_propagates_locked_and_needs_repair():
    from phonectl.devices.drivers.composite import CompositeDriver
    from phonectl.devices.pool import DevicePool
    from tests.conftest import FakeDriver

    ios = FakeDriver(device_id="i1")
    android = FakeDriver(device_id="a1")
    android.platform = "android"
    comp = CompositeDriver([ios, android])
    assert comp.locked is False and comp.needs_repair is False
    pool = DevicePool([comp])
    pool.refresh()
    assert all(d.state == "ready" for d in pool.list_devices())
    ios.locked = True
    pool.refresh()
    assert {d.id: d.state for d in pool.list_devices()}["i1"] == "locked"
    assert comp.locked is True
    ios.locked = False
    ios.needs_repair = True
    pool.refresh()
    assert {d.id: d.state for d in pool.list_devices()}["i1"] == "needs_repair"


def test_composite_flags_isolated_per_platform():
    """iOS 的 needs_repair/locked 不能串到 Android 卡片（曾导致安卓也显示「WDA 需修复」）。"""
    from phonectl.devices.drivers.composite import CompositeDriver
    from phonectl.devices.pool import DevicePool
    from tests.conftest import FakeDriver

    ios = FakeDriver(device_id="i1")
    android = FakeDriver(device_id="a1")
    android.platform = "android"
    comp = CompositeDriver([ios, android])
    ios.needs_repair = True
    android.locked = True
    pool = DevicePool([comp])
    pool.refresh()
    states = {d.id: d.state for d in pool.list_devices()}
    assert states == {"i1": "needs_repair", "a1": "locked"}
    assert comp.device_flags("i1") == (True, False)
    assert comp.device_flags("a1") == (False, True)
