"""tests/test_cluster_quota.py — 多副本共享租约配额（postgres 下两副本共用 TenantStore）。"""
from __future__ import annotations

import json
import time
from pathlib import Path

from fastapi.testclient import TestClient

from phonectl.config import Config
from phonectl.db import open_db
from phonectl.devices.pool import DevicePool
from phonectl.perceive.chain import PerceiveChain
from phonectl.perceive.tree import TreePerceiver
from phonectl.server.app import create_app
from phonectl.service import AppState
from services.cloud.tenant_store import TenantStore
from tests.conftest import FakeDriver
from tests.pg_util import isolated_schema

TOKEN = "q-tok"


def _app(monkeypatch, tmp: Path, replica_id: str, dev_id: str, tenant_store):
    monkeypatch.setenv("PHONECTL_DB_BACKEND", "postgres")
    monkeypatch.setenv("PHONECTL_REPLICA_ID", replica_id)
    monkeypatch.setenv("PHONECTL_REPLICA_HEARTBEAT", "5")
    cfg = Config(data_root=tmp / replica_id, templates_dir=tmp, profiles_dir=tmp, token=TOKEN)
    cfg.ensure_dirs()
    (cfg.profiles_dir / "flows.json").write_text(json.dumps({
        "slow": {"description": "slow", "steps": ["sleep 0.5"]}
    }), encoding="utf-8")
    st = AppState(cfg, pool=DevicePool([FakeDriver(dev_id)]), chain=PerceiveChain([TreePerceiver()]))
    st.refresh_devices()
    return create_app(st, TOKEN, tenant_store=tenant_store)


def test_cluster_quota_shared_lease_across_replicas(postgres_dsn: str, tmp_path: Path, monkeypatch):
    with isolated_schema(postgres_dsn) as (_schema, dsn):
        monkeypatch.setenv("PHONECTL_POSTGRES_DSN", dsn)
        ts = TenantStore(open_db("/tmp/t.db", dsn=dsn, backend="postgres"))
        t = ts.create_tenant("配额租户", max_concurrency=2)
        tid = t["id"]
        ts.bind_device(tid, "dev-a")
        ts.bind_device(tid, "dev-b")
        ts.bind_device(tid, "dev-a2")
        key = ts.create_key(tid, role="operator", scopes=[])["key"]
        HK = {"X-API-Key": key}
        app_a = _app(monkeypatch, tmp_path, "rep-a", "dev-a", ts)
        app_b = _app(monkeypatch, tmp_path, "rep-b", "dev-b", ts)
        try:
            with TestClient(app_a) as ca, TestClient(app_b) as cb:
                rs = ca.post("/flows/save", headers=HK, json={
                    "name": "slow", "flow": {"description": "slow", "steps": ["sleep 0.5"]}})
                assert rs.status_code == 200, rs.text
                # 两副本各占 1 个租约（limit=2）
                r1 = ca.post("/flows/slow/run", headers=HK, json={"device_id": "dev-a"})
                r2 = cb.post("/flows/slow/run", headers=HK, json={"device_id": "dev-b"})
                assert r1.status_code == 200, r1.text
                assert r2.status_code == 200, r2.text
                # 第三并发在任一 pat 副本都会被共享租约拒绝
                r3 = ca.post("/flows/slow/run", headers=HK, json={"device_id": "dev-a"})
                assert r3.status_code == 429, r3.text
                assert r3.json()["detail"]["code"] == "concurrency_limit_reached"
                r4 = cb.post("/flows/slow/run", headers=HK, json={"device_id": "dev-b"})
                assert r4.status_code == 429
                # 等前两个 run 完成后（watcher 释放租约）可再次进入
                deadline = time.time() + 4.0
                ok = False
                while time.time() < deadline:
                    r5 = ca.post("/flows/slow/run", headers=HK, json={"device_id": "dev-a"})
                    if r5.status_code == 200:
                        ok = True
                        break
                    assert r5.status_code == 429
                    time.sleep(0.15)
                assert ok
                # 租约确实共享在 PG：active_leases 最终能查到（可能刚释放，仅检查不报错）
                assert isinstance(ts.active_leases(tid), list)
        finally:
            for app in (app_a, app_b):
                for attr in ("task_queue", "subcontrols"):
                    obj = getattr(app.state, attr, None)
                    if obj is not None and hasattr(obj, "close"):
                        obj.close()
            ts.close()
