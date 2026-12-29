"""tests/test_coredevice_ddi.py — CoreDevice DDI（DeveloperDiskImage）惰性挂载与 doctor 检查。

复现依据（2026-12-28 本机实测 iPhone 16 Pro / iOS 27.3）：
- `cryptex uninstall com.apple.MobileAsset.DDI` 后再跑 `developer core-device get-device-info`，
  报 "The device does not offer the com.apple.coredevice.deviceinfo service, which its
  DeveloperDiskImage provides, and none is mounted. Mount one with `pymobiledevice3 mounter
  auto-mount`."；
- `mounter auto-mount` 后同一命令恢复正常（约 12s，iOS 17+ 要联网取 TSS 票据）。
"""
from __future__ import annotations

import subprocess

import pytest

pytest.importorskip("pymobiledevice3")

from phonectl import doctor
from phonectl.devices import coredevice_ddi as ddi
from phonectl.devices.capture import CaptureError
from phonectl.devices.capture_coredevice import CoreDeviceCapture
from phonectl.devices.coredevice_hid import CoreDeviceHidError, _DefaultPymobileBackend

DDI_ERR = (
    "2026-12-28 17:35:35 __main__ ERROR The device does not offer the "
    "com.apple.coredevice.deviceinfo service, which its DeveloperDiskImage provides, and "
    "none is mounted. Mount one with `pymobiledevice3 mounter auto-mount`."
)


class _P:
    def __init__(self, rc=0, out="", err=""):
        self.returncode, self.stdout, self.stderr = rc, out, err


@pytest.fixture(autouse=True)
def _clean_cache(monkeypatch):
    ddi.reset_cache()
    monkeypatch.setattr(ddi.time, "sleep", lambda _s: None)  # 退避重试不真睡
    yield
    ddi.reset_cache()


def test_ddi_missing_markers():
    assert ddi.ddi_missing(DDI_ERR) is True
    assert ddi.ddi_missing("DeveloperDiskImageNotMounted") is True
    assert ddi.ddi_missing("coredevice_error: device locked") is False
    assert ddi.ddi_missing("") is False


def test_ensure_ddi_mounted_runs_auto_mount_and_caches_failure(monkeypatch):
    calls = []

    def fake_run(cmd, **kw):
        calls.append(list(cmd))
        assert kw.get("capture_output") is True and kw.get("text") is True
        assert kw.get("env", {}).get("PYMOBILEDEVICE3_UDID") == "UDID-1"
        return _P(rc=1, err="TSS request failed: no network")

    monkeypatch.setattr(subprocess, "run", fake_run)
    ok, detail = ddi.ensure_ddi_mounted("UDID-1")
    assert ok is False and "TSS request failed" in detail
    assert "mounter" in calls[0] and "auto-mount" in calls[0]

    # 30s 内同一 udid 不再重复起子进程
    ok2, detail2 = ddi.ensure_ddi_mounted("UDID-1")
    assert ok2 is False and detail2 == detail and len(calls) == 1


def test_ensure_ddi_mounted_success(monkeypatch):
    seen = []

    def fake_run(cmd, **kw):
        seen.append(list(cmd))
        return _P(rc=0, err="DeveloperDiskImage mounted successfully")

    monkeypatch.setattr(subprocess, "run", fake_run)
    ok, detail = ddi.ensure_ddi_mounted("UDID-2")
    assert ok is True and "mounted successfully" in detail and len(seen) == 1


def test_coredevice_hid_auto_mounts_ddi_then_retries(monkeypatch):
    calls = []

    def fake_run(cmd, **kw):
        calls.append(list(cmd))
        if "auto-mount" in cmd:
            return _P(rc=0, err="DeveloperDiskImage mounted successfully")
        # 第一次 developer 命令：DDI 未挂载；重试（mount 之后）成功
        if sum(1 for c in calls if "developer" in c) == 1:
            return _P(rc=1, err=DDI_ERR)
        return _P(rc=0, out='{"ok": true}')

    monkeypatch.setattr(subprocess, "run", fake_run)
    b = _DefaultPymobileBackend("UDID-3")
    out = b._run(["developer", "core-device", "get-device-info"])
    assert '"ok": true' in out
    kinds = [("mount" if "auto-mount" in c else "dev") for c in calls]
    assert kinds == ["dev", "mount", "dev"]


def test_coredevice_hid_reports_mount_failure(monkeypatch):
    def fake_run(cmd, **kw):
        if "auto-mount" in cmd:
            return _P(rc=1, err="offline: cannot reach Apple TSS")
        return _P(rc=1, err=DDI_ERR)

    monkeypatch.setattr(subprocess, "run", fake_run)
    b = _DefaultPymobileBackend("UDID-4")
    with pytest.raises(CoreDeviceHidError, match="mounter auto-mount 失败"):
        b._run(["developer", "core-device", "get-device-info"])


def test_coredevice_hid_retries_with_backoff_until_service_ready(monkeypatch):
    """实测：auto-mount 返回成功后新服务还要几秒才可用（立即重试仍报 none is mounted）。"""
    calls = []

    def fake_run(cmd, **kw):
        calls.append(list(cmd))
        if "auto-mount" in cmd:
            return _P(rc=0, err="DeveloperDiskImage mounted successfully")
        devs = sum(1 for c in calls if "developer" in c)
        if devs <= 2:  # 首次 + 第 1 次重试仍报未挂载，第 2 次重试成功
            return _P(rc=1, err=DDI_ERR)
        return _P(rc=0, out='{"ok": true}')

    monkeypatch.setattr(subprocess, "run", fake_run)
    b = _DefaultPymobileBackend("UDID-4b")
    assert '"ok": true' in b._run(["developer", "core-device", "get-device-info"])
    kinds = [("mount" if "auto-mount" in c else "dev") for c in calls]
    assert kinds == ["dev", "mount", "dev", "dev"]


def test_auto_mount_cryptex_already_exists_is_not_failure(monkeypatch):
    def fake_run(cmd, **kw):
        return _P(rc=1, err="cryptexd rejected the request: install failed: system: "
                            "cryptex already exists (com.apple.security.cryptex: 17)")

    monkeypatch.setattr(subprocess, "run", fake_run)
    ok, detail = ddi.ensure_ddi_mounted("UDID-PENDING")
    assert ok is True and "already exists" in detail


def test_coredevice_capture_auto_mounts_ddi_then_retries(monkeypatch, tmp_path):
    calls = []

    def fake_run(cmd, **kw):
        calls.append(list(cmd))
        if "auto-mount" in cmd:
            return _P(rc=0, err="mounted")
        if sum(1 for c in calls if "developer" in c) == 1:
            return _P(rc=1, err=DDI_ERR.replace("deviceinfo", "screencaptureservice"))
        return _P(rc=0, out="ok")

    monkeypatch.setattr(subprocess, "run", fake_run)
    cap = CoreDeviceCapture("UDID-5", timeout=10.0)
    assert cap._run(["developer", "core-device", "screen-capture", "screenshot",
                     str(tmp_path / "a.png")], 10.0) == "ok"
    kinds = [("mount" if "auto-mount" in c else "dev") for c in calls]
    assert kinds == ["dev", "mount", "dev"]


def test_coredevice_capture_raises_after_failed_mount(monkeypatch):
    def fake_run(cmd, **kw):
        if "auto-mount" in cmd:
            return _P(rc=1, err="TSS timeout")
        return _P(rc=1, err=DDI_ERR)

    monkeypatch.setattr(subprocess, "run", fake_run)
    cap = CoreDeviceCapture("UDID-6")
    with pytest.raises(CaptureError, match="mounter auto-mount 失败"):
        cap._run(["developer", "core-device", "screen-capture", "screenshot", "/tmp/x.png"], 5.0)


def test_doctor_coredevice_ready_none_without_device(monkeypatch):
    monkeypatch.setattr(ddi, "attached_iphones", lambda: [])
    assert doctor._iphone_coredevice_ready_check() is None


def test_doctor_coredevice_ready_reports_missing_ddi_and_developer_mode(monkeypatch):
    monkeypatch.setattr(ddi, "attached_iphones",
                        lambda: [{"udid": "UDID-7", "name": "Test iPhone", "ios_version": "27.3"}])
    monkeypatch.setattr(ddi, "probe",
                        lambda udid, **kw: {"udid": udid, "ddi_mounted": False,
                                            "ddi_version": None, "developer_mode": False})
    item = doctor._iphone_coredevice_ready_check()
    assert item is not None and item["name"] == "coredevice_ready" and item["ok"] is False
    assert "DeveloperDiskImage 未挂载" in item["detail"] and "开发者模式未开启" in item["detail"]
    assert "mounter auto-mount" in item["hint"] and "amfi reveal-developer-mode" in item["hint"]
    assert item["required"] is False


def test_doctor_coredevice_ready_ok(monkeypatch):
    monkeypatch.setattr(ddi, "attached_iphones",
                        lambda: [{"udid": "UDID-8", "name": "Test iPhone", "ios_version": "27.3"}])
    monkeypatch.setattr(ddi, "probe",
                        lambda udid, **kw: {"udid": udid, "ddi_mounted": True,
                                            "ddi_version": "699.4", "developer_mode": True})
    item = doctor._iphone_coredevice_ready_check()
    assert item is not None and item["ok"] is True
    assert "DDI 已挂载 699.4" in item["detail"] and "开发者模式已开" in item["detail"]
    assert item["hint"] == ""


def test_doctor_coredevice_ready_unknown_state(monkeypatch):
    monkeypatch.setattr(ddi, "attached_iphones",
                        lambda: [{"udid": "UDID-9", "name": "Test iPhone", "ios_version": ""}])
    monkeypatch.setattr(ddi, "probe",
                        lambda udid, **kw: {"udid": udid, "ddi_mounted": None,
                                            "ddi_version": None, "developer_mode": None})
    item = doctor._iphone_coredevice_ready_check()
    assert item is not None and item["ok"] is False and "读不到 CoreDevice 状态" in item["detail"]
