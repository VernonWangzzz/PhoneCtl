from __future__ import annotations

import time

from phonectl.config import Config
from phonectl.devices.pool import DevicePool
from phonectl.perceive.chain import PerceiveChain
from phonectl.perceive.tree import TreePerceiver
from phonectl.service import AppState
from phonectl.stream import FramePump, get_pump, to_jpeg
from tests.conftest import FakeDriver, make_png


def make_state(tmp_path, drv):
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path)
    cfg.ensure_dirs()
    st = AppState(cfg, pool=DevicePool([drv]), chain=PerceiveChain([TreePerceiver()]))
    st.refresh_devices()
    return st


def test_to_jpeg_passthrough_and_convert():
    jpeg = b"\xff\xd8\xff\xe0fake"
    assert to_jpeg(jpeg) == jpeg
    out = to_jpeg(make_png(20, 20))
    assert out[:2] == b"\xff\xd8" and len(out) > 100


class CountingDriver(FakeDriver):
    def __init__(self):
        super().__init__()
        self.shots = 0

    def screenshot(self, device_id):
        self.shots += 1
        return make_png(40, 80, color=(self.shots % 256, 255, 255))


def test_pump_frame_and_rate(tmp_path):
    drv = CountingDriver()
    st = make_state(tmp_path, drv)
    pump = FramePump(st, "fake-1", fps=10, idle_timeout=0.2)
    pump.subscribe()
    try:
        first = pump.wait_next(-1, timeout=2)
        assert first is not None and first[0] >= 1
        assert first[1][:2] == b"\xff\xd8"
        v1 = first[0]
        second = pump.wait_next(v1, timeout=2)
        assert second is not None and second[0] > v1
        time.sleep(0.35)
        # 10fps × ~0.4s ≈ 4 帧，给足余量
        assert 2 <= drv.shots <= 10
    finally:
        pump.close()


def test_pump_shared_subscribers_one_fetch(tmp_path):
    drv = CountingDriver()
    st = make_state(tmp_path, drv)
    pump = FramePump(st, "fake-1", fps=20, idle_timeout=0.2)
    pump.subscribe()
    pump.subscribe()
    time.sleep(0.4)
    # 两个订阅者共享一份帧循环：截图次数 ≈ 帧数，不是 2 倍（相同帧会被去重）
    frames = pump.frames
    assert 2 <= frames <= drv.shots
    assert drv.shots < 20
    pump.unsubscribe()
    pump.close()


def test_pump_stops_after_idle(tmp_path):
    drv = CountingDriver()
    st = make_state(tmp_path, drv)
    pump = FramePump(st, "fake-1", fps=20, idle_timeout=0.2)
    pump.subscribe()
    assert pump.wait_next(-1, timeout=2) is not None
    pump.unsubscribe()
    time.sleep(0.6)
    assert pump.closed is True
    shots = drv.shots
    time.sleep(0.2)
    assert drv.shots == shots, "退订后应停止抓帧"


def test_wait_next_timeout(tmp_path):
    drv = CountingDriver()
    st = make_state(tmp_path, drv)
    pump = FramePump(st, "fake-1", fps=1, idle_timeout=0.1)
    assert pump.wait_next(-1, timeout=0.1) is None
    pump.close()


def test_get_pump_reuses_and_recreates_closed(tmp_path):
    drv = CountingDriver()
    st = make_state(tmp_path, drv)
    p1 = get_pump(st, "fake-1")
    assert get_pump(st, "fake-1") is p1
    p1.close()
    p2 = get_pump(st, "fake-1")
    assert p2 is not p1
    p2.close()


class BrokenShotDriver(CountingDriver):
    def screenshot(self, device_id):
        from phonectl.devices.drivers.base import DriverError

        raise DriverError("iPhone 已锁屏（测试）")


def test_wait_next_returns_fast_on_error_without_frame(tmp_path):
    drv = BrokenShotDriver()
    st = make_state(tmp_path, drv)
    pump = FramePump(st, "fake-1", fps=5, idle_timeout=0.2)
    pump.subscribe()
    try:
        t0 = time.monotonic()
        assert pump.wait_next(-1, timeout=3.0) is None
        assert time.monotonic() - t0 < 1.0, "出错时应快速返回而不是等到超时"
        assert pump.error and "锁屏" in pump.error
    finally:
        pump.close()


def test_composite_screenshot_jpeg_fast_path(tmp_path):
    from phonectl.devices.drivers.composite import CompositeDriver

    class JpegDriver(CountingDriver):
        def screenshot_jpeg(self, device_id, quality=60):
            return b"\xff\xd8fast"

        def screenshot(self, device_id):
            raise AssertionError("不应走慢路径")

    comp = CompositeDriver([JpegDriver()])
    assert comp.screenshot_jpeg("fake-1") == b"\xff\xd8fast"
