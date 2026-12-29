"""tests/test_cluster_recorder.py — 多副本共享录制：A start / B tap / A status+stop（真实 PG16）。"""
from __future__ import annotations

import time
from pathlib import Path

from fastapi.testclient import TestClient

from phonectl.config import Config
from phonectl.devices.pool import DevicePool
from phonectl.perceive.chain import PerceiveChain
from phonectl.perceive.tree import TreePerceiver
from phonectl.server.app import create_app
from phonectl.service import AppState
from tests.conftest import FakeDriver
from tests.pg_util import isolated_schema

TOKEN = "rec-tok"


def H():
    return {"X-PhoneCtl-Token": TOKEN}


def _app(monkeypatch, tmp: Path, replica_id: str, dev_id: str):
    monkeypatch.setenv("PHONECTL_DB_BACKEND", "postgres")
    monkeypatch.setenv("PHONECTL_REPLICA_ID", replica_id)
    monkeypatch.setenv("PHONECTL_REPLICA_URL", f"http://{replica_id}:8840")
    monkeypatch.setenv("PHONECTL_REPLICA_HEARTBEAT", "5")
    cfg = Config(data_root=tmp / replica_id, templates_dir=tmp, profiles_dir=tmp / replica_id / "profiles",
                 token=TOKEN)
    cfg.ensure_dirs()
    st = AppState(cfg, pool=DevicePool([FakeDriver(dev_id)]), chain=PerceiveChain([TreePerceiver()]))
    st.refresh_devices()
    return create_app(st, TOKEN)


def test_cluster_recording_shared_across_replicas(postgres_dsn: str, tmp_path: Path, monkeypatch):
    with isolated_schema(postgres_dsn) as (_schema, dsn):
        monkeypatch.setenv("PHONECTL_POSTGRES_DSN", dsn)
        app_a = _app(monkeypatch, tmp_path, "rep-a", "dev-a")
        app_b = _app(monkeypatch, tmp_path, "rep-b", "dev-b")
        try:
            with TestClient(app_a) as ca, TestClient(app_b) as cb:
                # 未 start 时动作不录制
                assert cb.post("/devices/dev-b/tap", headers=H(),
                               json={"x": 10, "y": 20, "norm": False}).status_code == 200
                st0 = ca.get("/record/status", headers=H()).json()
                assert st0["recording"] is False and st0["steps"] == []
                # A start → B 状态可见
                assert ca.post("/record/start", headers=H()).status_code == 200
                assert cb.get("/record/status", headers=H()).json()["recording"] is True
                # B 设备动作追加到共享录制，A 读到
                assert cb.post("/devices/dev-b/tap", headers=H(),
                               json={"x": 10, "y": 20, "norm": False}).status_code == 200
                assert cb.post("/devices/dev-b/swipe", headers=H(),
                               json={"x1": 0, "y1": 100, "x2": 0, "y2": 0}).status_code == 200
                assert cb.post("/devices/dev-b/type", headers=H(),
                               json={"text": "你好"}).status_code == 200
                st = ca.get("/record/status", headers=H()).json()
                assert st["recording"] is True
                assert st["steps"] == [{"op": "tapxy 10 20"}, {"op": "swipe up"}, {"op": "type 你好"}]
                # 任意副本 stop 生成 flow（返回值带步骤）
                rs = ca.post("/record/stop", headers=H(), json={"name": "rec1"})
                assert rs.status_code == 200, rs.text
                data = rs.json()
                assert data["flow"]["steps"] == [{"op": "tapxy 10 20"}, {"op": "swipe up"},
                                                 {"op": "type 你好"}]
                # 录完的 flow 写入共享 flows，B 可见
                fl = cb.get("/flows", headers=H()).json()["flows"]
                assert any(f["name"] == "rec1" for f in fl)
                assert cb.get("/flows/rec1", headers=H()).json()["flow"]["steps"][0]["op"] == "tapxy 10 20"
                assert cb.get("/record/status", headers=H()).json()["recording"] is False
        finally:
            for app in (app_a, app_b):
                for attr in ("task_queue", "subcontrols"):
                    obj = getattr(app.state, attr, None)
                    if obj is not None and hasattr(obj, "close"):
                        obj.close()


def test_sqlite_recording_unchanged_local(tmp_path: Path):
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path, token=TOKEN)
    cfg.ensure_dirs()
    st = AppState(cfg, pool=DevicePool([FakeDriver("dev-s")]), chain=PerceiveChain([TreePerceiver()]))
    st.refresh_devices()
    app = create_app(st, TOKEN)
    c = TestClient(app)
    c.post("/record/start", headers=H())
    c.post("/devices/dev-s/tap", headers=H(), json={"x": 1, "y": 2, "norm": False})
    assert c.get("/record/status", headers=H()).json()["steps"] == [{"op": "tapxy 1 2"}]
