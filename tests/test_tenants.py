from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from services.cloud.app import create_app
from services.cloud.tenant_store import TenantError, TenantStore

ADMIN = "adm-secret"


def test_tenant_store_crud_keys_verify_revoke_and_usage(tmp_path: Path):
    st = TenantStore(tmp_path / "t.db")
    t = st.create_tenant("测试一组", plan="team", max_devices=3, max_concurrency=2, max_tasks_per_day=5)
    assert t["id"].startswith("t_") and t["name"] == "测试一组" and t["max_tasks_per_day"] == 5
    with pytest.raises(TenantError) as e1:
        st.create_tenant("测试一组")
    assert e1.value.code == "duplicate_name"
    with pytest.raises(TenantError) as e2:
        st.create_tenant("")
    assert e2.value.code == "bad_name"
    with pytest.raises(TenantError) as e3:
        st.create_tenant("badq", max_devices=0)
    assert e3.value.code == "bad_quota"
    assert [x["id"] for x in st.list_tenants()] == [t["id"]]

    k = st.create_key(t["id"], role="operator", scopes=["devices", "flows", "devices"])
    assert k["key"].startswith(f"pck_{k['key_id']}_") and k["scopes"] == ["devices", "flows"]
    keys = st.list_keys(t["id"])
    assert len(keys) == 1 and "key" not in keys[0] and "key_hash" not in keys[0] and keys[0]["revoked"] is False
    info = st.verify_key(k["key"])
    assert info is not None and info["tenant"]["id"] == t["id"] and info["role"] == "operator"
    assert info["scopes"] == ["devices", "flows"] and info["last_used_at"]
    assert st.verify_key("pck_nope_nope") is None and st.verify_key("garbage") is None
    with pytest.raises(TenantError) as e4:
        st.create_key(t["id"], role="root")
    assert e4.value.code == "bad_role"
    with pytest.raises(TenantError) as e5:
        st.create_key("t_missing")
    assert e5.value.code == "not_found"

    # 停用租户 → key 失效；恢复后可用
    assert st.update_tenant(t["id"], disabled=True)["disabled"] is True
    assert st.verify_key(k["key"]) is None
    st.update_tenant(t["id"], disabled=False, plan="enterprise")
    assert st.verify_key(k["key"]) is not None
    with pytest.raises(TenantError):
        st.update_tenant("t_missing", plan="x")

    # 用量与配额（max_tasks_per_day=5）
    allowed, q = st.check_task_allowed(t["id"], extra_tasks=3, day="2026-12-22")
    assert allowed is True and q["used"] == 0 and q["remaining"] == 5
    u = st.record_usage(t["id"], tasks=3, device_seconds=12.5, day="2026-12-22")
    assert u["tasks"] == 3 and u["device_seconds"] == 12.5
    allowed, q = st.check_task_allowed(t["id"], extra_tasks=2, day="2026-12-22")
    assert allowed is True and q["used"] == 3 and q["remaining"] == 2
    allowed, q = st.check_task_allowed(t["id"], extra_tasks=3, day="2026-12-22")
    assert allowed is False and q["used"] == 3 and q["requested"] == 3
    st.record_usage(t["id"], tasks=3, day="2026-12-22")
    allowed, q = st.check_task_allowed(t["id"], extra_tasks=0, day="2026-12-22")
    assert allowed is False and q["used"] == 6 and q["remaining"] == 0
    # 另一天独立
    assert st.get_usage(t["id"], day="2026-12-23")["tasks"] == 0

    # 吊销
    assert st.revoke_key(k["key_id"]) is True
    assert st.revoke_key(k["key_id"]) is False
    assert st.verify_key(k["key"]) is None
    assert st.list_keys(t["id"])[0]["revoked"] is True

    # 删除租户级联删 keys
    k2 = st.create_key(t["id"])
    assert st.delete_tenant(t["id"]) is True
    assert st.get_tenant(t["id"]) is None
    assert st.list_keys(t["id"]) == []
    assert st.verify_key(k2["key"]) is None
    assert st.delete_tenant(t["id"]) is False
    st.close()


def test_cloud_http_admin_fail_closed_and_tenant_flow(tmp_path: Path):
    # 未配 admin token：健康可访问，管理端点 503 fail-closed
    c0 = TestClient(create_app(admin_token="", db_path=str(tmp_path / "noadm.db")))
    assert c0.get("/health").json()["admin_ready"] is False
    r0 = c0.post("/tenants", json={"name": "x"})
    assert r0.status_code == 503 and "cloud_admin_not_configured" in r0.text

    app = create_app(admin_token=ADMIN, db_path=str(tmp_path / "cloud.db"))
    c = TestClient(app)
    H = {"X-Cloud-Admin-Token": ADMIN}
    assert c.get("/health").json()["admin_ready"] is True
    # 管理端鉴权
    assert c.get("/tenants").status_code == 401
    assert c.get("/tenants", headers={"X-Cloud-Admin-Token": "wrong"}).status_code == 401
    # 创建租户 / 重复 / 校验
    r = c.post("/tenants", headers=H, json={"name": "客户A", "plan": "team", "max_devices": 4,
                                            "max_concurrency": 2, "max_tasks_per_day": 2})
    assert r.status_code == 200, r.text
    tid = r.json()["tenant"]["id"]
    assert c.post("/tenants", headers=H, json={"name": "客户A"}).status_code == 400
    assert c.post("/tenants", headers=H, json={"name": "bad", "max_concurrency": 0}).status_code == 422
    assert c.get("/tenants", headers=H).json()["tenants"][0]["id"] == tid
    # PATCH 配额/禁用
    r = c.patch(f"/tenants/{tid}", headers=H, json={"plan": "enterprise", "max_devices": 6})
    assert r.json()["tenant"]["plan"] == "enterprise" and r.json()["tenant"]["max_devices"] == 6
    assert c.patch("/tenants/t_nope", headers=H, json={"plan": "x"}).status_code == 404
    # 建 Key
    rk = c.post(f"/tenants/{tid}/keys", headers=H, json={"role": "operator", "scopes": ["devices", "ai"]})
    assert rk.status_code == 200, rk.text
    key = rk.json()["key"]["key"]
    assert key.startswith("pck_") and rk.json()["key"]["scopes"] == ["devices", "ai"]
    assert c.post(f"/tenants/{tid}/keys", headers=H, json={"role": "root"}).status_code == 400
    assert c.post("/tenants/t_nope/keys", headers=H, json={}).status_code == 404
    kl = c.get(f"/tenants/{tid}/keys", headers=H).json()["keys"]
    assert len(kl) == 1 and "key" not in kl[0] and "key_hash" not in kl[0]
    # 租户自助 /me
    assert c.get("/me").status_code == 401
    assert c.get("/me", headers={"X-API-Key": "pck_bad_bad"}).status_code == 401
    me = c.get("/me", headers={"X-API-Key": key})
    assert me.status_code == 200 and me.json()["tenant"]["id"] == tid and me.json()["role"] == "operator"
    # 用量上报 + 配额 429
    u1 = c.post("/usage/report", headers={"X-API-Key": key}, json={"tasks": 2, "device_seconds": 5.5})
    assert u1.status_code == 200 and u1.json()["usage"]["tasks"] == 2 and u1.json()["quota"]["remaining"] == 0
    u2 = c.post("/usage/report", headers={"X-API-Key": key}, json={"tasks": 1})
    assert u2.status_code == 429 and u2.json()["detail"]["code"] == "quota_exceeded"
    # 不涉及任务的用量不受配额影响
    u3 = c.post("/usage/report", headers={"X-API-Key": key}, json={"tasks": 0, "device_seconds": 9})
    assert u3.status_code == 200 and u3.json()["usage"]["device_seconds"] == 14.5
    au = c.get(f"/tenants/{tid}/usage", headers=H).json()
    assert au["usage"]["tasks"] == 2 and au["quota"]["max_tasks_per_day"] == 2
    # 吊销 key → /me 401，管理端 revoke 不存在 404
    kid = rk.json()["key"]["key_id"]
    assert c.delete(f"/keys/{kid}", headers=H).status_code == 200
    assert c.delete(f"/keys/{kid}", headers=H).status_code == 404
    assert c.get("/me", headers={"X-API-Key": key}).status_code == 401
    # 停用租户 → 另一个有效 key 也 401
    k2 = c.post(f"/tenants/{tid}/keys", headers=H, json={"role": "viewer"}).json()["key"]["key"]
    assert c.get("/me", headers={"X-API-Key": k2}).status_code == 200
    c.patch(f"/tenants/{tid}", headers=H, json={"disabled": True})
    assert c.get("/me", headers={"X-API-Key": k2}).status_code == 401
    # 删除租户
    assert c.delete(f"/tenants/{tid}", headers=H).status_code == 200
    assert c.get(f"/tenants/{tid}", headers=H).status_code == 404


def test_tenant_cli(tmp_path: Path):
    repo = Path(__file__).resolve().parents[1]
    db = str(tmp_path / "cli.db")

    def run(*args, ok=True):
        r = subprocess.run([sys.executable, "-m", "phonectl", "tenant", *args, "--db", db],
                           cwd=str(repo), capture_output=True, text=True, timeout=30)
        if ok:
            assert r.returncode == 0, (args, r.stdout, r.stderr)
        return r

    out = run("create", "--name", "CLI租户", "--plan", "team", "--max-devices", "3", "--max-concurrency", "2",
              "--max-tasks-per-day", "9").stdout
    import json as _json

    t = _json.loads(out)
    assert t["name"] == "CLI租户" and t["max_devices"] == 3 and t["max_tasks_per_day"] == 9
    lst = _json.loads(run("list").stdout)
    assert [x["id"] for x in lst] == [t["id"]]
    kout = run("key-create", "--tenant-id", t["id"], "--role", "admin", "--scopes", "devices,ai").stdout
    key_line = next(line for line in kout.splitlines() if line.startswith("pck_"))
    kid = next(line for line in kout.splitlines() if line.startswith("{"))  # JSON follows; parse whole tail
    j = _json.loads(kout[kout.index("{"):])
    assert j["role"] == "admin" and j["scopes"] == ["devices", "ai"]
    vout = _json.loads(run("verify", "--key", key_line).stdout)
    assert vout["tenant"]["id"] == t["id"] and vout["role"] == "admin"
    assert run("revoke", "--key", j["key_id"]).stdout.strip() == "revoked"
    rv = run("verify", "--key", key_line, ok=False)
    assert rv.returncode == 1 and "invalid_or_revoked" in rv.stderr
    assert json_loads(run("usage", "--tenant-id", t["id"]).stdout)["tasks"] == 0
    assert run("delete", "--tenant-id", t["id"]).stdout.strip() == "deleted"
    r_bad = run("create", "", ok=False)
    assert r_bad.returncode != 0


def json_loads(s: str):
    import json as _json

    return _json.loads(s)


def test_tenant_device_binding_store_http_cli(tmp_path: Path):
    st = TenantStore(tmp_path / "d.db")
    t = st.create_tenant("绑定租户")
    assert st.list_tenant_devices(t["id"]) == []
    b = st.bind_device(t["id"], " dev-1 ")
    assert b["device_id"] == "dev-1" and st.list_tenant_devices(t["id"]) == ["dev-1"]
    st.bind_device(t["id"], "dev-1")  # 幂等
    st.bind_device(t["id"], "dev-2")
    assert st.list_tenant_devices(t["id"]) == ["dev-1", "dev-2"]
    assert st.tenant_has_device(t["id"], "dev-1") and not st.tenant_has_device(t["id"], "dev-9")
    assert st.unbind_device(t["id"], "dev-1") is True
    assert st.unbind_device(t["id"], "dev-1") is False
    assert st.list_tenant_devices(t["id"]) == ["dev-2"]
    with pytest.raises(TenantError) as e:
        st.bind_device(t["id"], " ")
    assert e.value.code == "bad_device"
    with pytest.raises(TenantError) as e2:
        st.bind_device("t_missing", "x")
    assert e2.value.code == "not_found"
    st.delete_tenant(t["id"])
    assert st.list_tenant_devices(t["id"]) == []

    # HTTP 管理端
    adm = "adm2"
    c = TestClient(create_app(admin_token=adm, db_path=str(tmp_path / "h.db")))
    H = {"X-Cloud-Admin-Token": adm}
    tid = c.post("/tenants", headers=H, json={"name": "H"}).json()["tenant"]["id"]
    assert c.get(f"/tenants/{tid}/devices", headers=H).json()["devices"] == []
    r = c.post(f"/tenants/{tid}/devices", headers=H, json={"device_id": "real-1"})
    assert r.status_code == 200 and r.json()["devices"] == ["real-1"]
    assert c.get(f"/tenants/{tid}/devices", headers=H).json()["devices"] == ["real-1"]
    assert c.post("/tenants/t_nope/devices", headers=H, json={"device_id": "x"}).status_code == 404
    assert c.post(f"/tenants/{tid}/devices", headers=H, json={"device_id": ""}).status_code == 400
    assert c.delete(f"/tenants/{tid}/devices/none", headers=H).status_code == 404
    assert c.delete(f"/tenants/{tid}/devices/real-1", headers=H).status_code == 200
    assert c.get(f"/tenants/{tid}/devices", headers=H).json()["devices"] == []
    # /me 含 devices
    key = c.post(f"/tenants/{tid}/keys", headers=H, json={"role": "operator"}).json()["key"]["key"]
    c.post(f"/tenants/{tid}/devices", headers=H, json={"device_id": "real-2"})
    me = c.get("/me", headers={"X-API-Key": key}).json()
    assert me["devices"] == ["real-2"]

    # CLI
    repo = Path(__file__).resolve().parents[1]
    db = str(tmp_path / "cli2.db")

    def run(*args, ok=True):
        rr = subprocess.run([sys.executable, "-m", "phonectl", "tenant", *args, "--db", db],
                            cwd=str(repo), capture_output=True, text=True, timeout=30)
        if ok:
            assert rr.returncode == 0, (args, rr.stdout, rr.stderr)
        return rr

    import json as _json

    t2 = _json.loads(run("create", "--name", "CLI绑定").stdout)
    bout = _json.loads(run("bind-device", "--tenant-id", t2["id"], "--device", "cdev-1").stdout)
    assert bout["devices"] == ["cdev-1"]
    assert _json.loads(run("devices", "--tenant-id", t2["id"]).stdout)["devices"] == ["cdev-1"]
    assert run("unbind-device", "--tenant-id", t2["id"], "--device", "cdev-1").stdout.strip() == "unbound"
    assert run("unbind-device", "--tenant-id", t2["id"], "--device", "cdev-1", ok=False).returncode == 1
    assert _json.loads(run("devices", "--tenant-id", t2["id"]).stdout)["devices"] == []


def test_device_bind_enforces_max_devices(tmp_path: Path):
    st = TenantStore(tmp_path / "q.db")
    t = st.create_tenant("限额户", max_devices=1)
    b1 = st.bind_device(t["id"], "d1")
    assert b1["device_id"] == "d1"
    # 同设备重复绑定幂等，不占额外名额
    assert st.bind_device(t["id"], "d1")["created_at"] == b1["created_at"]
    with pytest.raises(TenantError) as e:
        st.bind_device(t["id"], "d2")
    assert e.value.code == "device_limit"
    assert st.list_tenant_devices(t["id"]) == ["d1"]
    # 解绑释放名额；提高上限后可继续绑定
    assert st.unbind_device(t["id"], "d1") is True
    assert st.bind_device(t["id"], "d2")["device_id"] == "d2"
    st.update_tenant(t["id"], max_devices=2)
    assert st.bind_device(t["id"], "d3")["device_id"] == "d3"
    with pytest.raises(TenantError) as e2:
        st.bind_device(t["id"], "d4")
    assert e2.value.code == "device_limit"
    st.close()

    # HTTP 409
    adm = "adm-q"
    c = TestClient(create_app(admin_token=adm, db_path=str(tmp_path / "hq.db")))
    H = {"X-Cloud-Admin-Token": adm}
    tid = c.post("/tenants", headers=H, json={"name": "H限", "max_devices": 1}).json()["tenant"]["id"]
    assert c.post(f"/tenants/{tid}/devices", headers=H, json={"device_id": "x1"}).status_code == 200
    r = c.post(f"/tenants/{tid}/devices", headers=H, json={"device_id": "x2"})
    assert r.status_code == 409 and "device_limit" in r.text
    assert c.get(f"/tenants/{tid}/devices", headers=H).json()["devices"] == ["x1"]

    # CLI 非 0
    repo = Path(__file__).resolve().parents[1]
    db = str(tmp_path / "cli3.db")

    def run(*args, ok=True):
        rr = subprocess.run([sys.executable, "-m", "phonectl", "tenant", *args, "--db", db],
                            cwd=str(repo), capture_output=True, text=True, timeout=30)
        if ok:
            assert rr.returncode == 0, (args, rr.stdout, rr.stderr)
        return rr

    import json as _json

    t2 = _json.loads(run("create", "--name", "CLI限", "--max-devices", "1").stdout)
    run("bind-device", "--tenant-id", t2["id"], "--device", "c1")
    bad = run("bind-device", "--tenant-id", t2["id"], "--device", "c2", ok=False)
    assert bad.returncode == 1 and "device_limit" in bad.stderr


def test_lease_store_concurrency_ttl_renew_and_cascade(tmp_path: Path):
    st = TenantStore(tmp_path / "lease.db")
    t = st.create_tenant("租约户", max_concurrency=1)
    tid = t["id"]
    a = st.acquire_lease(tid, kind="control", ttl=10, now=100)
    assert a["ok"] is True and a["active"] == 1 and a["limit"] == 1 and a["expires_at"] == 110.0
    # 并发上限 1：未过期时第二个被拒
    b = st.acquire_lease(tid, kind="schedule", ttl=10, now=105)
    assert b["ok"] is False and b["code"] == "concurrency_limit_reached" and b["active"] == 1
    # 过期后自动清理并允许新租约
    c = st.acquire_lease(tid, kind="schedule", ttl=20, now=111)
    assert c["ok"] is True and len(st.active_leases(tid, now=111)) == 1
    assert st.release_lease(a["lease_id"]) is False  # 已过期清理
    # 续租延长有效期
    assert st.renew_lease(c["lease_id"], ttl=30, now=112) is True
    assert st.acquire_lease(tid, ttl=5, now=125)["ok"] is False  # 续租到 142
    d = st.acquire_lease(tid, ttl=5, now=143)
    assert d["ok"] is True
    assert st.release_lease(d["lease_id"]) is True
    assert st.active_leases(tid, now=143) == []
    # 未知/停用租户
    assert st.acquire_lease("t_nope")["code"] == "not_found"
    st.update_tenant(tid, disabled=True)
    assert st.acquire_lease(tid)["code"] == "disabled"
    st.update_tenant(tid, disabled=False)
    e = st.acquire_lease(tid)
    assert e["ok"] is True
    # 删租户级联清理租约
    st.delete_tenant(tid)
    assert st.active_leases(tid) == []
    st.close()


def test_lease_keeper_auto_renew_keeps_lease_alive(tmp_path: Path):
    import time

    from services.cloud.tenant_store import LeaseKeeper

    st = TenantStore(tmp_path / "keep.db")
    t = st.create_tenant("续租户", max_concurrency=1)
    tid = t["id"]
    a = st.acquire_lease(tid, kind="control", ttl=0.4)
    assert a["ok"] is True
    keeper = LeaseKeeper(st, a["lease_id"], ttl=0.4, interval=0.08).start()
    try:
        time.sleep(0.62)  # 超过原 TTL(0.4s)，但后台已续租多次
        assert keeper.renewals >= 2 and keeper.lost is False
        b = st.acquire_lease(tid)
        assert b["ok"] is False and b["code"] == "concurrency_limit_reached"
        assert len(st.active_leases(tid)) == 1
    finally:
        keeper.stop()
    assert keeper.running is False
    assert st.release_lease(a["lease_id"]) is True
    # 租约被外部删除 → keeper 标记 lost 并退出
    d = st.acquire_lease(tid)
    assert d["ok"] is True
    k2 = LeaseKeeper(st, d["lease_id"], ttl=0.4, interval=0.05).start()
    st.release_lease(d["lease_id"])
    time.sleep(0.25)
    assert k2.lost is True and k2.running is False
    k2.stop()
    st.close()


def test_remote_agent_binding_store_http_cli(tmp_path: Path):
    st = TenantStore(tmp_path / "ra.db")
    t = st.create_tenant("远程户")
    tid = t["id"]
    assert st.list_remote_agents(tid) == []
    b1 = st.bind_remote_agent(tid, " ra-1 ")
    assert b1["agent_id"] == "ra-1" and st.list_remote_agents(tid) == ["ra-1"]
    st.bind_remote_agent(tid, "ra-1")  # 幂等
    st.bind_remote_agent(tid, "ra-2")
    assert st.list_remote_agents(tid) == ["ra-1", "ra-2"]
    assert st.tenant_has_remote_agent(tid, "ra-1") and not st.tenant_has_remote_agent(tid, "ra-9")
    assert st.unbind_remote_agent(tid, "ra-1") is True
    assert st.unbind_remote_agent(tid, "ra-1") is False
    assert st.list_remote_agents(tid) == ["ra-2"]
    with pytest.raises(TenantError) as e:
        st.bind_remote_agent(tid, " ")
    assert e.value.code == "bad_remote_agent"
    with pytest.raises(TenantError) as e2:
        st.bind_remote_agent("t_missing", "x")
    assert e2.value.code == "not_found"
    st.delete_tenant(tid)
    assert st.list_remote_agents(tid) == []
    st.close()

    adm = "adm-ra"
    c = TestClient(create_app(admin_token=adm, db_path=str(tmp_path / "hra.db")))
    H = {"X-Cloud-Admin-Token": adm}
    tid2 = c.post("/tenants", headers=H, json={"name": "H远程"}).json()["tenant"]["id"]
    assert c.get(f"/tenants/{tid2}/remote-agents", headers=H).json()["remote_agents"] == []
    r = c.post(f"/tenants/{tid2}/remote-agents", headers=H, json={"agent_id": "ra-1"})
    assert r.status_code == 200 and r.json()["remote_agents"] == ["ra-1"]
    assert c.post("/tenants/t_nope/remote-agents", headers=H, json={"agent_id": "x"}).status_code == 404
    assert c.post(f"/tenants/{tid2}/remote-agents", headers=H, json={"agent_id": ""}).status_code == 400
    assert c.delete(f"/tenants/{tid2}/remote-agents/none", headers=H).status_code == 404
    key = c.post(f"/tenants/{tid2}/keys", headers=H, json={"role": "operator"}).json()["key"]["key"]
    assert c.get("/me", headers={"X-API-Key": key}).json()["remote_agents"] == ["ra-1"]
    assert c.delete(f"/tenants/{tid2}/remote-agents/ra-1", headers=H).status_code == 200
    assert c.get(f"/tenants/{tid2}/remote-agents", headers=H).json()["remote_agents"] == []

    repo = Path(__file__).resolve().parents[1]
    db = str(tmp_path / "cli4.db")

    def run(*args, ok=True):
        rr = subprocess.run([sys.executable, "-m", "phonectl", "tenant", *args, "--db", db],
                            cwd=str(repo), capture_output=True, text=True, timeout=30)
        if ok:
            assert rr.returncode == 0, (args, rr.stdout, rr.stderr)
        return rr

    import json as _json

    t3 = _json.loads(run("create", "--name", "CLI远程").stdout)
    bout = _json.loads(run("bind-remote", "--tenant-id", t3["id"], "--agent", "ra-cli").stdout)
    assert bout["remote_agents"] == ["ra-cli"]
    assert _json.loads(run("remote-agents", "--tenant-id", t3["id"]).stdout)["remote_agents"] == ["ra-cli"]
    assert run("unbind-remote", "--tenant-id", t3["id"], "--agent", "ra-cli").stdout.strip() == "unbound"
    assert run("unbind-remote", "--tenant-id", t3["id"], "--agent", "ra-cli", ok=False).returncode == 1


def test_tenant_remote_methods_config_store_http_cli(tmp_path: Path):
    st = TenantStore(tmp_path / "rm.db")
    t = st.create_tenant("方法户", remote_methods=["observe", "list_devices", "observe"])
    tid = t["id"]
    assert t["remote_methods"] == ["observe", "list_devices"]
    assert st.get_tenant(tid)["remote_methods"] == ["observe", "list_devices"]
    # 未知方法拒绝
    with pytest.raises(TenantError) as e:
        st.create_tenant("坏方法", remote_methods=["observe", "rm_rf"])
    assert e.value.code == "bad_remote_methods" and "rm_rf" in e.value.message
    with pytest.raises(TenantError) as e2:
        st.update_tenant(tid, remote_methods=["evil"])
    assert e2.value.code == "bad_remote_methods"
    # 更新为另一组方法；未传该参数时保持不变；传 None 清空回退默认
    assert st.update_tenant(tid, remote_methods=["run_flow", "observe"])["remote_methods"] == ["run_flow", "observe"]
    assert st.update_tenant(tid, plan="team")["remote_methods"] == ["run_flow", "observe"]
    assert st.update_tenant(tid, remote_methods=None)["remote_methods"] is None
    assert st.get_tenant(tid)["remote_methods"] is None
    st.close()

    adm = "adm-rm"
    c = TestClient(create_app(admin_token=adm, db_path=str(tmp_path / "hrm.db")))
    H = {"X-Cloud-Admin-Token": adm}
    r = c.post("/tenants", headers=H, json={"name": "H方法", "remote_methods": ["observe", "run_flow"]})
    assert r.status_code == 200, r.text
    tid2 = r.json()["tenant"]["id"]
    assert r.json()["tenant"]["remote_methods"] == ["observe", "run_flow"]
    bad = c.post("/tenants", headers=H, json={"name": "H坏", "remote_methods": ["nope"]})
    assert bad.status_code == 400 and "bad_remote_methods" in bad.text
    p = c.patch(f"/tenants/{tid2}", headers=H, json={"remote_methods": ["observe"]})
    assert p.status_code == 200 and p.json()["tenant"]["remote_methods"] == ["observe"]
    # PATCH 不带 remote_methods 字段不清空
    p2 = c.patch(f"/tenants/{tid2}", headers=H, json={"plan": "pro"})
    assert p2.json()["tenant"]["remote_methods"] == ["observe"]
    # PATCH 显式 null 清空
    p3 = c.patch(f"/tenants/{tid2}", headers=H, json={"remote_methods": None})
    assert p3.json()["tenant"]["remote_methods"] is None
    p4 = c.patch(f"/tenants/{tid2}", headers=H, json={"remote_methods": ["bogus"]})
    assert p4.status_code == 400 and "bad_remote_methods" in p4.text
    # /me 返回租户配置
    key = c.post(f"/tenants/{tid2}/keys", headers=H, json={"role": "operator"}).json()["key"]["key"]
    c.patch(f"/tenants/{tid2}", headers=H, json={"remote_methods": ["list_devices"]})
    assert c.get("/me", headers={"X-API-Key": key}).json()["tenant"]["remote_methods"] == ["list_devices"]

    repo = Path(__file__).resolve().parents[1]
    db = str(tmp_path / "cli5.db")

    def run(*args, ok=True):
        rr = subprocess.run([sys.executable, "-m", "phonectl", "tenant", *args, "--db", db],
                            cwd=str(repo), capture_output=True, text=True, timeout=30)
        if ok:
            assert rr.returncode == 0, (args, rr.stdout, rr.stderr)
        return rr

    import json as _json

    t3 = _json.loads(run("create", "--name", "CLI方法").stdout)
    out = _json.loads(run("set-remote-methods", "--tenant-id", t3["id"], "--methods", "observe,list_devices").stdout)
    assert out["remote_methods"] == ["observe", "list_devices"]
    bad_cli = run("set-remote-methods", "--tenant-id", t3["id"], "--methods", "bogus", ok=False)
    assert bad_cli.returncode == 1 and "bad_remote_methods" in bad_cli.stderr
    cleared = _json.loads(run("set-remote-methods", "--tenant-id", t3["id"], "--methods", "default").stdout)
    assert cleared["remote_methods"] is None
