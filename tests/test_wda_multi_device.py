"""多 iPhone 支持：MultiWdaDriver 为每台 device 建独立 state dir/iphon-use 会话，互不串台。"""
from __future__ import annotations

import json

import pytest

import phonectl.devices.drivers.wda as wda_mod
from phonectl.config import Config
from phonectl.devices.drivers.base import DriverError
from phonectl.devices.drivers.wda import MultiWdaDriver, WdaDriver, prepare_device_state_dir
from phonectl.models import Device


class _StubDriver:
    platform = "ios"

    def __init__(self, udid):
        self.udid = udid
        self.calls = []
        self.needs_repair = False
        self.locked = False

    def observe(self, device_id):
        self.calls.append(("observe", device_id))
        return {"dev": device_id, "udid": self.udid}

    def screenshot(self, device_id):
        self.calls.append(("screenshot", device_id))
        return f"shot:{device_id}".encode()

    def repair(self, rebuild=False):
        self.calls.append(("repair", rebuild))
        return True


def _cfg(tmp_path):
    state = tmp_path / "state"
    state.mkdir(parents=True, exist_ok=True)
    (state / "config.json").write_text(json.dumps({
        "udid": "UDID-A", "team_id": "ABCDE12345", "bundle_id": "com.example.wda",
        "source_dir": str(tmp_path / "src"), "local_port": 18110, "device_port": 8100,
    }))
    return Config(data_root=tmp_path / "data", iphone_use_state=state, templates_dir=tmp_path,
                  profiles_dir=tmp_path)


def test_prepare_extra_device_state_dir_unique_port(tmp_path):
    cfg = _cfg(tmp_path)
    sd1 = prepare_device_state_dir(cfg, "UDID-B")
    sd2 = prepare_device_state_dir(cfg, "UDID-C")
    c1 = json.loads((sd1 / "config.json").read_text())
    c2 = json.loads((sd2 / "config.json").read_text())
    assert c1["udid"] == "UDID-B" and c2["udid"] == "UDID-C"
    assert c1["team_id"] == "ABCDE12345" and c1["bundle_id"] == "com.example.wda"
    assert c1["source_dir"].endswith("/src") and c1["device_port"] == 8100
    assert len({18110, c1["local_port"], c2["local_port"]}) == 3
    # 幂等：再次准备同一 udid 保留端口
    sd1b = prepare_device_state_dir(cfg, "UDID-B")
    assert sd1b == sd1 and json.loads((sd1b / "config.json").read_text())["local_port"] == c1["local_port"]


def test_multi_driver_lists_all_and_routes_by_device(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    fake_devices = [
        Device(id="UDID-A", platform="ios", name="A", state="ready"),
        Device(id="UDID-B", platform="ios", name="B", state="ready"),
    ]
    created = {}

    def factory(dev):
        created[dev.id] = _StubDriver(dev.id)
        return created[dev.id]

    drv = MultiWdaDriver(cfg, device_lister=lambda: fake_devices, child_factory=factory)
    devs = drv.list_devices()
    assert [d.id for d in devs] == ["UDID-A", "UDID-B"]
    assert set(created) == {"UDID-A", "UDID-B"}
    assert drv.observe("UDID-B") == {"dev": "UDID-B", "udid": "UDID-B"}
    assert drv.observe("UDID-A") == {"dev": "UDID-A", "udid": "UDID-A"}
    assert created["UDID-A"].calls == [("observe", "UDID-A")]
    assert created["UDID-B"].calls == [("observe", "UDID-B")]
    assert drv.screenshot("UDID-B") == b"shot:UDID-B"
    assert drv.repair(device_id="UDID-B") is True
    assert created["UDID-B"].calls[-1] == ("repair", False)
    assert created["UDID-A"].calls == [("observe", "UDID-A")]
    with pytest.raises(DriverError):
        drv.observe("NOPE")


def test_multi_driver_builds_isolated_wda_children(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    fake_devices = [
        Device(id="UDID-A", platform="ios", name="A", state="ready"),
        Device(id="UDID-B", platform="ios", name="B", state="ready"),
    ]
    drv = MultiWdaDriver(cfg, device_lister=lambda: fake_devices)
    drv.list_devices()
    a = drv._children["UDID-A"]
    b = drv._children["UDID-B"]
    assert isinstance(a, WdaDriver) and isinstance(b, WdaDriver)
    assert a.cfg.iphone_use_state == cfg.iphone_use_state
    assert b.cfg.iphone_use_state != cfg.iphone_use_state
    assert b.cfg.iphone_use_state.name == "UDID-B"
    assert a.client.state_dir == cfg.iphone_use_state
    assert b.client.state_dir == b.cfg.iphone_use_state
    # 子驱动只认自己的 udid（list_devices filter）
    monkeypatch.setattr(wda_mod, "_devices_from_devicectl", lambda timeout=40: fake_devices)
    assert [d.id for d in b.list_devices()] == ["UDID-B"]
    # device_flags 按设备映射
    b.needs_repair = True
    assert drv.device_flags("UDID-B") == (True, False)
    assert drv.device_flags("UDID-A") == (False, False)


def test_composite_uses_per_device_flags(tmp_path):
    from phonectl.devices.drivers.composite import CompositeDriver
    from phonectl.models import Device as Dev

    cfg = _cfg(tmp_path)
    class _MultiStub:
        platform = "ios"
        needs_repair = True  # 聚合为 True（有一台需修复）
        locked = False
        def list_devices(self):
            return [Dev(id="A", platform="ios", state="ready"), Dev(id="B", platform="ios", state="ready")]
        def device_flags(self, device_id):
            return (device_id == "B", False)

    comp = CompositeDriver([_MultiStub()])
    assert comp.device_flags("A") == (False, False)
    assert comp.device_flags("B") == (True, False)


def test_rebuild_cooldown_persisted_per_device(tmp_path):
    cfg = _cfg(tmp_path)
    d = WdaDriver(cfg, udid="UDID-X")
    assert d.last_build_at == 0.0
    d.last_build_at = 123456.0
    d._save_last_build_at()
    assert (cfg.data_root / "wda_rebuild" / "UDID-X.json").is_file()
    d2 = WdaDriver(cfg, udid="UDID-X")
    assert d2.last_build_at == 123456.0
    d3 = WdaDriver(cfg, udid="UDID-Y")
    assert d3.last_build_at == 0.0
