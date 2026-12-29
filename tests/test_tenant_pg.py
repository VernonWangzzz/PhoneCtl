"""tests/test_tenant_pg.py — TenantStore 真实 Postgres 行为（租户/Key/租约并发/用量/设备）。"""
from __future__ import annotations

import threading
from pathlib import Path

from phonectl.db import open_db
from services.cloud.tenant_store import TenantError, TenantStore
from tests.pg_util import isolated_schema


def test_tenant_store_postgres_basics(postgres_dsn: str):
    with isolated_schema(postgres_dsn) as (_schema, dsn):
        db = open_db("/tmp/u.db", dsn=dsn, backend="postgres")
        s = TenantStore(db)
        t = s.create_tenant("租户甲", max_devices=1, max_concurrency=2, max_tasks_per_day=5)
        tid = t["id"]
        assert t["max_concurrency"] == 2 and t["disabled"] is False
        try:
            s.create_tenant("租户甲")
            raise AssertionError("expected duplicate_name")
        except TenantError as e:
            assert e.code == "duplicate_name"
        upd = s.update_tenant(tid, max_devices=2, max_tasks_per_day=10, remote_methods=["list_devices"])
        assert upd["max_devices"] == 2 and upd["remote_methods"] == ["list_devices"]
        # Key / 验证 / 吊销
        k = s.create_key(tid, role="operator", scopes=["devices"])
        assert s.verify_key(k["key"])["tenant"]["id"] == tid
        assert s.verify_key("bad-key") is None
        assert s.revoke_key(k["key_id"]) is True
        assert s.verify_key(k["key"]) is None
        # 设备/远程 agent 绑定（ON CONFLICT DO NOTHING 可重复）
        s.bind_device(tid, "dev1")
        s.bind_device(tid, "dev1")
        assert s.tenant_has_device(tid, "dev1") and s.list_tenant_devices(tid) == ["dev1"]
        s.bind_device(tid, "dev2")
        try:
            s.bind_device(tid, "dev3")
            raise AssertionError("expected device_limit")
        except TenantError as e:
            assert e.code == "device_limit"
        s.bind_remote_agent(tid, "ag1")
        s.bind_remote_agent(tid, "ag1")
        assert s.tenant_has_remote_agent(tid, "ag1") and s.list_remote_agents(tid) == ["ag1"]
        # 用量 upsert 累加 / 每日任务上限
        u1 = s.record_usage(tid, tasks=2, device_seconds=1.5)
        u2 = s.record_usage(tid, tasks=3, device_seconds=0.5)
        assert u2["tasks"] == 5 and u2["device_seconds"] == 2.0
        assert s.check_task_allowed(tid, extra_tasks=1)[0] is True
        assert s.check_task_allowed(tid, extra_tasks=6)[0] is False  # 5+6 > 10
        # 租约：限额 2
        l1 = s.acquire_lease(tid, ttl=100, now=1000.0)
        l2 = s.acquire_lease(tid, ttl=100, now=1000.0)
        l3 = s.acquire_lease(tid, ttl=100, now=1000.0)
        assert l1["ok"] and l2["ok"] and l3["ok"] is False and l3["code"] == "concurrency_limit_reached"
        assert s.renew_lease(l1["lease_id"], ttl=50, now=1010.0) is True
        assert s.release_lease(l1["lease_id"]) is True
        assert s.acquire_lease(tid, ttl=10, now=1020.0)["ok"] is True
        # 过期释放后可再领
        db.close()


def test_tenant_store_postgres_concurrent_leases(postgres_dsn: str):
    with isolated_schema(postgres_dsn) as (_schema, dsn):
        db0 = open_db("/tmp/u.db", dsn=dsn, backend="postgres")
        s0 = TenantStore(db0)
        t = s0.create_tenant("并发租户", max_concurrency=2)
        tid = t["id"]
        db0.close()
        results: list[dict] = []
        errs: list[Exception] = []
        lock = threading.Lock()

        def worker(i: int) -> None:
            db = open_db(f"/tmp/w{i}.db", dsn=dsn, backend="postgres")
            s = TenantStore(db)
            try:
                r = s.acquire_lease(tid, ttl=60, now=2000.0)
                with lock:
                    results.append(r)
            except Exception as exc:  # noqa: BLE001
                with lock:
                    errs.append(exc)
            finally:
                db.close()

        ts = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        [x.start() for x in ts]
        [x.join() for x in ts]
        assert not errs, errs
        ok = [r for r in results if r["ok"]]
        denied = [r for r in results if not r["ok"]]
        assert len(ok) == 2 and len(denied) == 6
        assert all(r["code"] == "concurrency_limit_reached" for r in denied)
        db = open_db("/tmp/chk.db", dsn=dsn, backend="postgres")
        s = TenantStore(db)
        assert len(s.active_leases(tid, now=2001.0)) == 2
        db.close()
