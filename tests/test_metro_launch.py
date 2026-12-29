from __future__ import annotations

from phonectl.config import Config
from phonectl.devices.drivers.wda import WdaDriver


class Stub:
    def __init__(self):
        self.calls = []

    def call(self, tool, args=None, timeout=60):
        self.calls.append((tool, args or {}))
        return {"ok": True}


def make(tmp_path, bundles=("com.example.rndebug",)):
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path,
                 metro_bundles=tuple(bundles))
    d = WdaDriver(cfg)
    d.client = Stub()
    d._ready = True  # 跳过 ensure_ready
    return d


def test_non_metro_bundle_uses_pua_launch(tmp_path):
    d = make(tmp_path)
    d.launch("udid", "com.apple.Preferences")
    assert d.client.calls[-1][0] == "launch_app"
    assert d.client.calls[-1][1]["bundle_id"] == "com.apple.Preferences"


def test_metro_bundle_uses_devicectl_with_js_location(tmp_path, monkeypatch):
    d = make(tmp_path)
    called = {}

    def fake_run(cmd, **kw):
        called["cmd"] = cmd

        class R:
            returncode = 0
            stdout = stderr = ""

        return R()

    monkeypatch.setattr("phonectl.devices.drivers.wda.subprocess.run", fake_run)
    monkeypatch.setattr("phonectl.devices.drivers.wda.time.sleep", lambda s: None)
    monkeypatch.setattr(WdaDriver, "_ensure_metro", lambda self, wait_seconds=120: None)
    monkeypatch.setattr(WdaDriver, "_lan_ip", staticmethod(lambda: "10.1.2.3"))
    d.launch("udid", "com.example.rndebug")
    cmd = called["cmd"]
    assert cmd[:6] == ["xcrun", "devicectl", "device", "process", "launch", "--device"]
    assert "-RCT_jsLocation" in cmd and "10.1.2.3:8081" in cmd
    assert d.client.calls == []


def test_metro_bundle_failure_reports_tail(tmp_path, monkeypatch):
    d = make(tmp_path)

    class R:
        returncode = 1
        stdout = ""
        stderr = "device locked"

    monkeypatch.setattr("phonectl.devices.drivers.wda.subprocess.run", lambda *a, **k: R())
    monkeypatch.setattr(WdaDriver, "_ensure_metro", lambda self, wait_seconds=120: None)
    monkeypatch.setattr(WdaDriver, "_lan_ip", staticmethod(lambda: "10.1.2.3"))
    try:
        d.launch("udid", "com.example.rndebug")
    except Exception as exc:  # noqa: BLE001
        assert "device locked" in str(exc)
        return
    raise AssertionError("should raise")
