"""tests/test_cluster_routes.py — 控制面把本地设备/run 路由写入 Redis（网关共享路由表）。"""
from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from phonectl.config import Config
from phonectl.coord import RedisClient
from phonectl.devices.pool import DevicePool
from phonectl.perceive.chain import PerceiveChain
from phonectl.perceive.tree import TreePerceiver
from phonectl.server.app import create_app
from phonectl.service import AppState
from tests.conftest import FakeDriver
from tests.pg_util import isolated_schema

TOKEN = "cr-tok"


def test_control_writes_device_and_run_routes_to_redis(postgres_dsn: str, redis_url: str,
                                                       tmp_path: Path, monkeypatch):
    with isolated_schema(postgres_dsn) as (_schema, dsn):
        monkeypatch.setenv("PHONECTL_DB_BACKEND", "postgres")
        monkeypatch.setenv("PHONECTL_POSTGRES_DSN", dsn)
        monkeypatch.setenv("PHONECTL_REDIS_URL", redis_url)
        monkeypatch.setenv("PHONECTL_REPLICA_ID", "rep-r")
        monkeypatch.setenv("PHONECTL_REPLICA_URL", "http://rep-r:8840")
        monkeypatch.setenv("PHONECTL_REPLICA_HEARTBEAT", "2")
        cfg = Config(data_root=tmp_path / "rep-r", templates_dir=tmp_path, profiles_dir=tmp_path, token=TOKEN)
        cfg.ensure_dirs()
        (cfg.profiles_dir / "flows.json").write_text(json.dumps({
            "demo": {"description": "route demo", "steps": ["log hi", "sleep 0.05"]}
        }), encoding="utf-8")
        st = AppState(cfg, pool=DevicePool([FakeDriver("dev-r")]), chain=PerceiveChain([TreePerceiver()]))
        st.refresh_devices()
        app = create_app(st, TOKEN)
        rc = RedisClient.from_url(redis_url)
        dev_key = "phonectl:gw:route:device:dev-r"
        try:
            with TestClient(app) as c:
                # 启动心跳已把本地设备路由写入 Redis
                raw = rc.get(dev_key)
                assert raw is not None, "device route missing"
                assert json.loads(raw)["upstream"] == "http://rep-r:8840"
                rs = c.post("/flows/save", headers={"X-PhoneCtl-Token": TOKEN}, json={
                    "name": "demo", "flow": {"description": "route demo", "steps": ["log hi", "sleep 0.05"]}})
                assert rs.status_code == 200, rs.text
                # 运行流程 → run 路由写入 Redis
                r = c.post("/flows/demo/run", headers={"X-PhoneCtl-Token": TOKEN}, json={"device_id": "dev-r"})
                assert r.status_code == 200, r.text
                run_id = r.json()["run_id"]
                key = f"phonectl:gw:route:run:{run_id}"
                raw2 = rc.get(key)
                assert raw2 is not None and json.loads(raw2)["upstream"] == "http://rep-r:8840"
                rc.delete(key)
        finally:
            rc.delete(dev_key)
            for attr in ("task_queue", "subcontrols"):
                obj = getattr(app.state, attr, None)
                if obj is not None and hasattr(obj, "close"):
                    obj.close()
