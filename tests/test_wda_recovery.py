"""WDA 恢复路径：未就绪自动重试一次 start，仍失败置 needs_repair；repair() 可显式修复。"""
from __future__ import annotations

import pytest

from phonectl.config import Config
from phonectl.devices.drivers.base import DriverError
from phonectl.devices.drivers.wda import WdaDriver
from phonectl.devices.pool import DevicePool
from phonectl.models import Device


class StubClient:
    def __init__(self, ready_seq, configured=True, service_ready=True, status_raises=False):
        self.ready_seq = list(ready_seq)
        self.configured = configured
        self.service_ready = service_ready
        self.status_raises = status_raises
        self.calls = []

    def call(self, tool, args=None, timeout=60):
        args = args or {}
        self.calls.append((tool, args))
        if tool == "setup":
            action = args.get("action")
            if action == "status":
                if self.status_raises:
                    raise DriverError("status failed")
                return {"configured": self.configured, "service": {"ready": self.service_ready}}
            if action in ("start", "build", "stop"):
                return {"ok": True, "stopped_jobs": []}
        if tool == "ready":
            item = self.ready_seq.pop(0) if self.ready_seq else {"ready": False}
            return item
        return {}


def make_driver(tmp_path, client):
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path)
    d = WdaDriver(cfg)
    d.client = client
    return d


def test_ensure_ready_recovers_after_one_retry(tmp_path):
    client = StubClient([
        {"ready": False, "state": "not_ready"},
        {"ready": True, "viewport": {"width": 402, "height": 874}},
    ])
    d = make_driver(tmp_path, client)
    d.ensure_ready()
    assert d.needs_repair is False and d._ready is True
    starts = [a for t, a in client.calls if t == "setup" and a.get("action") == "start"]
    assert len(starts) == 1  # service 已 ready 的前提下，只为重试 start 了一次
    assert d.screen_size("x") == (402, 874)


def test_ensure_ready_marks_needs_repair_after_failure(tmp_path):
    client = StubClient([{"ready": False}, {"ready": False}])
    d = make_driver(tmp_path, client)
    with pytest.raises(DriverError) as ei:
        d.ensure_ready()
    assert "WDA 未就绪" in str(ei.value)
    assert d.needs_repair is True and d.repair_attempts == 1


def test_repair_succeeds_and_clears_flag(tmp_path):
    client = StubClient([{"ready": True, "viewport": {"width": 390, "height": 844}}])
    d = make_driver(tmp_path, client)
    d.needs_repair = True
    assert d.repair() is True
    assert d.needs_repair is False and d._ready is True
    assert any(t == "setup" and a.get("action") == "start" for t, a in client.calls)


def test_repair_failure_keeps_flag(tmp_path):
    client = StubClient([{"ready": False}])
    d = make_driver(tmp_path, client)
    assert d.repair() is False and d.needs_repair is True


def test_ensure_ready_unconfigured_raises(tmp_path):
    client = StubClient([], configured=False)
    d = make_driver(tmp_path, client)
    with pytest.raises(DriverError) as ei:
        d.ensure_ready()
    assert "尚未配置" in str(ei.value)


def test_pool_marks_needs_repair(tmp_path):
    d = make_driver(tmp_path, StubClient([]))
    d.needs_repair = True
    d.list_devices = lambda: [Device(id="u1", platform="ios", state="ready", name="iPhone")]
    pool = DevicePool([d])
    pool.refresh()
    assert pool.list_devices()[0].state == "needs_repair"


def test_locked_phone_raises_without_restarting_wda(tmp_path):
    client = StubClient([{"error": {"code": "phone_locked", "message": "Unlock the iPhone"}}])
    d = make_driver(tmp_path, client)
    with pytest.raises(DriverError) as ei:
        d.ensure_ready()
    assert "已锁屏" in str(ei.value)
    assert d.locked is True and d.needs_repair is False
    starts = [a for t, a in client.calls if t == "setup" and a.get("action") == "start"]
    assert starts == [], "锁屏不应重启 WDA"


def test_locked_clears_after_unlock(tmp_path):
    client = StubClient([
        {"error": {"code": "phone_locked"}},
        {"ready": True, "viewport": {"width": 402, "height": 874}},
    ])
    d = make_driver(tmp_path, client)
    with pytest.raises(DriverError):
        d.ensure_ready()
    assert d.locked is True
    d.ensure_ready()  # 解锁后重试（_ready 仍是 False）
    assert d.locked is False and d._ready is True


def test_pool_marks_locked(tmp_path):
    d = make_driver(tmp_path, StubClient([]))
    d.locked = True
    d.list_devices = lambda: [Device(id="u2", platform="ios", state="ready", name="iPhone")]
    pool = DevicePool([d])
    pool.refresh()
    assert pool.list_devices()[0].state == "locked"


def test_device_busy_message(tmp_path):
    client = StubClient([])
    client.call = lambda tool, args=None, timeout=60: {
        "error": {"code": "device_busy"}, "_is_error": True, "_tool": "pua_setup"}
    d = make_driver(tmp_path, client)
    with pytest.raises(DriverError) as ei:
        d.ensure_ready()
    assert "占用" in str(ei.value)


def test_auto_rebuild_after_retry_start_fails(tmp_path):
    client = StubClient([
        {"ready": False}, {"ready": False},
        {"ready": True, "viewport": {"width": 402, "height": 874}},
    ])
    d = make_driver(tmp_path, client)
    d.ensure_ready()
    assert d._ready is True and d.needs_repair is False
    actions = [a.get("action") for t, a in client.calls if t == "setup"]
    assert actions.count("build") == 1
    log = (tmp_path / "repair.log").read_text()
    assert "setup build" in log and "rebuild ready" in log
    assert d.last_build_at > 0


def test_auto_rebuild_respects_cooldown(tmp_path):
    client = StubClient([{"ready": False}] * 8)
    d = make_driver(tmp_path, client)
    with pytest.raises(DriverError):
        d.ensure_ready()
    builds = lambda: [a for t, a in client.calls if t == "setup" and a.get("action") == "build"]
    assert len(builds()) == 1 and d.needs_repair is True
    d._ready = False
    with pytest.raises(DriverError):
        d.ensure_ready()
    assert len(builds()) == 1  # 冷却期内不重复 build


def test_repair_rebuild_flag(tmp_path):
    client = StubClient([{"ready": True, "viewport": {"width": 402, "height": 874}}])
    d = make_driver(tmp_path, client)
    assert d.repair(rebuild=True) is True
    actions = [a.get("action") for t, a in client.calls if t == "setup"]
    assert "build" in actions and "start" in actions
    assert "rebuild" in (tmp_path / "repair.log").read_text()


class JobClient(StubClient):
    """模拟 iPhone Use 的异步 build job：setup build 返回 job_id，status 轮询到 succeeded/failed。"""

    def __init__(self, ready_seq, job_states):
        super().__init__(ready_seq)
        self.job_states = list(job_states)

    def call(self, tool, args=None, timeout=60):
        args = args or {}
        if tool == "setup" and args.get("action") == "build":
            self.calls.append((tool, args))
            return {"ok": True, "job_id": "j1", "job": {"id": "j1", "state": "queued"}}
        if tool == "setup" and args.get("action") == "status" and args.get("job_id"):
            self.calls.append((tool, args))
            st = self.job_states.pop(0) if self.job_states else "succeeded"
            return {"ok": True, "jobs": [{"id": "j1", "state": st}]}
        return super().call(tool, args, timeout)


def test_auto_rebuild_polls_job_until_succeeded(tmp_path):
    client = JobClient([
        {"ready": False}, {"ready": False},
        {"ready": True, "viewport": {"width": 402, "height": 874}},
    ], ["running", "running", "succeeded"])
    d = make_driver(tmp_path, client)
    d.ensure_ready()
    assert d._ready is True
    status_calls = [a for t, a in client.calls if t == "setup" and a.get("action") == "status" and a.get("job_id") == "j1"]
    assert len(status_calls) >= 2
    assert not any(a.get("wait_seconds") for t, a in client.calls if t == "setup" and a.get("action") == "build")


def test_rebuild_job_failed_returns_false(tmp_path):
    client = JobClient([{"ready": True}], ["failed"])
    d = make_driver(tmp_path, client)
    assert d.repair(rebuild=True) is False and d.needs_repair is True
    # build 失败后不能假装成功去 start
    assert not any(t == "setup" and a.get("action") == "start" for t, a in client.calls)
    assert "failed" in (tmp_path / "repair.log").read_text()


def test_ensure_ready_clears_stale_needs_repair_when_ready(tmp_path):
    """_ready=True 但残留 needs_repair：复核 ready 后清标记，不重启 setup。"""
    client = StubClient([{"ready": True, "viewport": {"width": 402, "height": 874}}])
    d = make_driver(tmp_path, client)
    d._ready = True
    d.needs_repair = True
    d.ensure_ready()
    assert d.needs_repair is False and d._ready is True
    starts = [a for t, a in client.calls if t == "setup" and a.get("action") == "start"]
    assert starts == []


def test_repair_failed_start_but_still_ready_clears_flag(tmp_path):
    """setup start 没成功但 WDA 实际还 ready（画面流正常）：复核后算成功并清 needs_repair。"""
    client = StubClient([
        {"ready": False},
        {"ready": True, "viewport": {"width": 402, "height": 874}},
    ])
    d = make_driver(tmp_path, client)
    d._ready = True
    d.needs_repair = True
    assert d.repair() is True
    assert d.needs_repair is False and d._ready is True


def test_repair_while_locked_does_not_set_needs_repair(tmp_path):
    client = StubClient([{"error": {"code": "phone_locked"}}])
    d = make_driver(tmp_path, client)
    assert d.repair() is False
    assert d.locked is True and d.needs_repair is False
