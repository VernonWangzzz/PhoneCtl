from __future__ import annotations

from pathlib import Path

from phonectl.config import Config
from phonectl.devices.pool import DevicePool
from phonectl.perceive.chain import PerceiveChain
from phonectl.perceive.tree import TreePerceiver
from phonectl.scheduler.ai_task import _tenant_schedule_guard, fire_schedule
from phonectl.service import AppState
from services.cloud.tenant_store import TenantStore
from tests.conftest import FakeDriver


class FakeLlm:
    def __init__(self):
        self.calls = []

    def chat_completion(self, messages, tools=None, temperature=0.0):
        self.calls.append(list(messages))
        return {"role": "assistant", "content": "巡检完成"}


def test_tenant_guard_flow_ownership_quota_and_flags(tmp_path: Path):
    ts = TenantStore(tmp_path / "t.db")
    t = ts.create_tenant("限次", max_devices=2, max_tasks_per_day=1)
    tid = t["id"]
    ts.bind_device(tid, "dev-1")
    rec = {"name": f"tenant-{tid}-job", "kind": "flow", "device_id": "dev-1", "flow": "x"}
    # 未配置 tenant_store → fail-closed
    g0 = _tenant_schedule_guard(rec, None)
    assert g0 is not None and "tenant_store_required" in g0.error
    # 绑定设备 → 通过并计 1 次任务
    assert _tenant_schedule_guard(rec, ts) is None
    assert ts.get_usage(tid)["tasks"] == 1
    # 同日第二次 → 配额拦截（不再计入）
    g1 = _tenant_schedule_guard(rec, ts)
    assert g1 is not None and "quota_exceeded" in g1.error and "1/1" in g1.error
    assert ts.get_usage(tid)["tasks"] == 1
    # 未绑定设备 → device_forbidden（设备检查先于配额）
    g2 = _tenant_schedule_guard({**rec, "device_id": "dev-2"}, ts)
    assert g2 is not None and g2.error == "device_forbidden"
    # 缺 device_id
    g3 = _tenant_schedule_guard({**rec, "device_id": None}, ts)
    assert g3 is not None and g3.error == "tenant_schedule_requires_device_id"
    # 未知租户 / 停用租户
    g4 = _tenant_schedule_guard({"name": "tenant-t_deadbeef-x", "kind": "flow", "device_id": "dev-1"}, ts)
    assert g4 is not None and g4.error == "tenant_not_found"
    ts.update_tenant(tid, disabled=True)
    g5 = _tenant_schedule_guard(rec, ts)
    assert g5 is not None and g5.error == "tenant_disabled"
    # 非租户任务名不受 guard 影响
    assert _tenant_schedule_guard({"name": "master-job", "kind": "flow"}, None) is None
    ts.close()


def test_tenant_guard_ai_selectors_and_fire_schedule_integration(tmp_path: Path):
    ts = TenantStore(tmp_path / "t.db")
    t = ts.create_tenant("AI租户", max_devices=2, max_tasks_per_day=0)
    tid = t["id"]
    ts.bind_device(tid, "dev-ok")
    base = {"name": f"tenant-{tid}-ai", "kind": "ai",
            "payload": {"goal": "检查", "devices": {"mode": "ids", "device_ids": ["dev-ok"]}}}
    # 非法选择器 fail-closed
    for sel in ["all", "group:g", {"mode": "all"}, {}, None]:
        g = _tenant_schedule_guard({**base, "payload": {**base["payload"], "devices": sel}}, ts)
        assert g is not None and g.error == "tenant_schedule_requires_explicit_devices", (sel, g)
    # 未绑定 id
    g = _tenant_schedule_guard({**base, "payload": {**base["payload"], "devices": {"mode": "ids", "device_ids": ["dev-ok", "dev-x"]}}}, ts)
    assert g is not None and g.error == "device_forbidden"

    # 真实 fire_schedule（假 LLM + FakeDriver，dry-run 不触碰设备）
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path, token="x")
    cfg.ensure_dirs()
    st = AppState(cfg, pool=DevicePool([FakeDriver("dev-ok")]), chain=PerceiveChain([TreePerceiver()]))
    st.refresh_devices()
    llm = FakeLlm()
    res = fire_schedule(cfg, {**base, "payload": {**base["payload"], "dry_run": True, "max_steps": 2}},
                        ai_state=st, ai_client=llm, tenant_store=ts)
    assert getattr(res, "ok", False) is True, res
    assert res.run_id and "ai-" in str(res.run_id)
    assert ts.get_usage(tid)["tasks"] == 1
    # 解绑后再次触发 → device_forbidden，且不再计配额
    ts.unbind_device(tid, "dev-ok")
    res2 = fire_schedule(cfg, base, ai_state=st, ai_client=llm, tenant_store=ts)
    assert getattr(res2, "ok", True) is False and res2.error == "device_forbidden"
    assert ts.get_usage(tid)["tasks"] == 1
    ts.close()


def test_fire_schedule_acquires_and_releases_shared_lease(tmp_path: Path):
    ts = TenantStore(tmp_path / "t.db")
    t = ts.create_tenant("租约调度", max_devices=2, max_concurrency=1, max_tasks_per_day=0)
    tid = t["id"]
    ts.bind_device(tid, "dev-ok")
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path, token="x")
    cfg.ensure_dirs()
    st = AppState(cfg, pool=DevicePool([FakeDriver("dev-ok")]), chain=PerceiveChain([TreePerceiver()]))
    st.refresh_devices()
    rec = {"name": f"tenant-{tid}-ai", "kind": "ai",
           "payload": {"goal": "检查", "devices": {"mode": "ids", "device_ids": ["dev-ok"]},
                       "dry_run": True, "max_steps": 2}}
    # 其他进程/来源先占住租约 → 调度触发失败，且不计日任务配额
    ext = ts.acquire_lease(tid, kind="other", ttl=60)
    assert ext["ok"] is True
    res = fire_schedule(cfg, rec, ai_state=st, ai_client=FakeLlm(), tenant_store=ts)
    assert getattr(res, "ok", True) is False
    assert str(res.error).startswith("concurrency_limit_reached"), res.error
    assert ts.get_usage(tid)["tasks"] == 0
    assert len(ts.active_leases(tid)) == 1
    # 释放后可执行；执行完租约也已释放
    assert ts.release_lease(ext["lease_id"]) is True
    res2 = fire_schedule(cfg, rec, ai_state=st, ai_client=FakeLlm(), tenant_store=ts)
    assert getattr(res2, "ok", False) is True, res2
    assert ts.get_usage(tid)["tasks"] == 1
    assert ts.active_leases(tid) == []
    # skip_lease=True（控制面已持有控制租约）：不再重复占用并发槽
    ext2 = ts.acquire_lease(tid, kind="control", ttl=60)
    assert ext2["ok"] is True
    res3 = fire_schedule(cfg, rec, ai_state=st, ai_client=FakeLlm(), tenant_store=ts, skip_lease=True)
    assert getattr(res3, "ok", False) is True, res3
    assert ts.release_lease(ext2["lease_id"]) is True
    assert ts.active_leases(tid) == []
    ts.close()


def test_fire_schedule_auto_renews_lease_beyond_ttl(tmp_path: Path, monkeypatch):
    import threading
    import time

    class SlowLlm(FakeLlm):
        def chat_completion(self, messages, tools=None, temperature=0.0):
            time.sleep(1.0)
            return super().chat_completion(messages, tools, temperature)

    monkeypatch.setenv("PHONECTL_TENANT_LEASE_TTL", "0.4")
    ts = TenantStore(tmp_path / "t.db")
    t = ts.create_tenant("续租调度", max_devices=2, max_concurrency=1, max_tasks_per_day=0)
    tid = t["id"]
    ts.bind_device(tid, "dev-ok")
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path, token="x")
    cfg.ensure_dirs()
    st = AppState(cfg, pool=DevicePool([FakeDriver("dev-ok")]), chain=PerceiveChain([TreePerceiver()]))
    st.refresh_devices()
    rec = {"name": f"tenant-{tid}-ai", "kind": "ai",
           "payload": {"goal": "检查", "devices": {"mode": "ids", "device_ids": ["dev-ok"]},
                       "dry_run": True, "max_steps": 2}}
    out: dict = {}

    def run():
        out["res"] = fire_schedule(cfg, rec, ai_state=st, ai_client=SlowLlm(), tenant_store=ts)

    th = threading.Thread(target=run, daemon=True)
    th.start()
    try:
        time.sleep(0.68)  # 超过 TTL 0.4s，但续租线程应保持租约
        probe = ts.acquire_lease(tid, kind="probe")
        assert probe["ok"] is False and probe["code"] == "concurrency_limit_reached"
        assert len(ts.active_leases(tid)) == 1
    finally:
        th.join(timeout=5)
    assert getattr(out.get("res"), "ok", False) is True
    assert ts.get_usage(tid)["tasks"] == 1
    assert ts.active_leases(tid) == []
    assert ts.acquire_lease(tid)["ok"] is True
    ts.close()


def test_tenant_guard_expired_tenant(tmp_path: Path):
    import time

    ts = TenantStore(tmp_path / "t.db")
    t = ts.create_tenant("到期户", max_devices=1, max_tasks_per_day=0)
    tid = t["id"]
    ts.bind_device(tid, "dev-1")
    ts.update_tenant(tid, expires_at=time.time() - 1)
    rec = {"name": f"tenant-{tid}-job", "kind": "flow", "device_id": "dev-1", "flow": "x"}
    g = _tenant_schedule_guard(rec, ts)
    assert g is not None and g.error == "tenant_expired"
    # 续期后恢复
    ts.update_tenant(tid, expires_at=time.time() + 3600)
    assert _tenant_schedule_guard(rec, ts) is None
    ts.close()
