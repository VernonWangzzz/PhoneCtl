import pytest

from phonectl.devices.pool import Busy, DevicePool
from tests.conftest import FakeDriver


async def test_lease_exclusive(fake_driver):
    pool = DevicePool([fake_driver])
    pool.refresh()
    lease = await pool.acquire("fake-1")
    with pytest.raises(Busy):
        await pool.acquire("fake-1")
    await pool.release(lease)
    lease2 = await pool.acquire("fake-1")
    assert lease2.device.id == "fake-1"
    await pool.release(lease2)


async def test_refresh_marks_offline_when_device_gone(fake_driver):
    pool = DevicePool([fake_driver])
    pool.refresh()
    assert pool.list_devices()[0].state == "ready"
    fake_driver.list_devices = lambda: []
    pool.refresh()
    assert pool.list_devices()[0].state == "offline"


async def test_driver_for(fake_driver):
    pool = DevicePool([fake_driver])
    pool.refresh()
    assert pool.driver_for("fake-1") is fake_driver
    with pytest.raises(KeyError):
        pool.driver_for("nope")


def test_busy_clears_after_release_even_if_refresh_replaced_object():
    """回归：acquire 期间 refresh 用驱动返回的新 Device 对象替换池内对象，release 后状态必须回到 ready（之前会永久 busy）。"""
    drv = FakeDriver()
    pool = DevicePool([drv])
    pool.refresh()
    lease = pool.acquire_sync("fake-1")
    assert pool.list_devices()[0].state == "busy"
    pool.refresh()  # 轮询/心跳：驱动返回新对象，池内对象被替换
    assert pool.list_devices()[0].state == "busy"
    pool.release_sync(lease)
    assert pool.list_devices()[0].state == "ready"
    pool.refresh()
    assert pool.list_devices()[0].state == "ready"
