"""tests/test_cluster_flows.py — 多副本共享 flows/groups/recorded flow（真实 PG16）。"""
from __future__ import annotations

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

TOKEN = "cf-tok"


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


def _close(apps):
    for app in apps:
        for attr in ("task_queue", "subcontrols"):
            obj = getattr(app.state, attr, None)
            if obj is not None and hasattr(obj, "close"):
                obj.close()


def test_cluster_flows_save_get_run_across_replicas(postgres_dsn: str, tmp_path: Path, monkeypatch):
    with isolated_schema(postgres_dsn) as (_schema, dsn):
        monkeypatch.setenv("PHONECTL_POSTGRES_DSN", dsn)
        app_a = _app(monkeypatch, tmp_path, "rep-a", "dev-a")
        app_b = _app(monkeypatch, tmp_path, "rep-b", "dev-b")
        try:
            with TestClient(app_a) as ca, TestClient(app_b) as cb:
                body = {"name": "demo", "flow": {"description": "d1", "steps": ["log hello", "sleep 0.05"]}}
                r = ca.post("/flows/save", headers=H(), json=body)
                assert r.status_code == 200, r.text
                assert r.json()["path"] == "shared"
                # B 可见
                fl = cb.get("/flows", headers=H()).json()
                assert any(f["name"] == "demo" for f in fl["flows"])
                fg = cb.get("/flows/demo", headers=H())
                assert fg.status_code == 200 and fg.json()["flow"]["steps"] == ["log hello", "sleep 0.05"]
                # B 修改 → A 可见
                r2 = cb.post("/flows/save", headers=H(),
                             json={"name": "demo", "flow": {"description": "d2", "steps": ["log hi"]}})
                assert r2.status_code == 200
                assert ca.get("/flows/demo", headers=H()).json()["flow"]["description"] == "d2"
                # 跨副本运行共享 flow
                rr = cb.post("/flows/demo/run", headers=H(), json={"device_id": "dev-b"})
                assert rr.status_code == 200, rr.text
                rid = rr.json()["run_id"]
                import time
                deadline = time.time() + 5
                snap = {}
                while time.time() < deadline:
                    snap = cb.get(f"/runs/{rid}", headers=H()).json()
                    if snap.get("state") != "running":
                        break
                    time.sleep(0.05)
                assert snap["state"] == "done", snap
                # 自定义 flows 路径也进共享
                rc = ca.post("/flows/save", headers=H(),
                             json={"name": "alt", "flows": "/tmp/shared-alt.json",
                                   "flow": {"description": "a", "steps": ["log x"]}})
                assert rc.status_code == 200
                assert any(f["name"] == "alt" for f in cb.get("/flows?flows=/tmp/shared-alt.json",
                                                               headers=H()).json()["flows"])
        finally:
            _close([app_a, app_b])


def test_cluster_groups_and_aliases_shared(postgres_dsn: str, tmp_path: Path, monkeypatch):
    with isolated_schema(postgres_dsn) as (_schema, dsn):
        monkeypatch.setenv("PHONECTL_POSTGRES_DSN", dsn)
        app_a = _app(monkeypatch, tmp_path, "rep-a", "dev-a")
        app_b = _app(monkeypatch, tmp_path, "rep-b", "dev-b")
        try:
            with TestClient(app_a) as ca, TestClient(app_b) as cb:
                r = ca.put("/groups/g1", headers=H(), json={"device_ids": ["dev-b"]})
                assert r.status_code == 200, r.text
                gb = cb.get("/groups", headers=H()).json()
                assert gb["groups"]["g1"] == ["dev-b"]
                # 别名跨副本（/groups 返回共享 aliases）
                ra = ca.put("/devices/dev-a/alias", headers=H(), json={"alias": "测试机"})
                assert ra.status_code == 200 and ra.json()["alias"] == "测试机"
                assert cb.get("/groups", headers=H()).json()["aliases"]["dev-a"] == "测试机"
                # 设备分组作用到 group actions 目标
                act = cb.post("/groups/g1/actions", headers=H(),
                              json={"device_ids": [], "action": "type", "params": {"text": "hi"}})
                assert act.status_code == 200, act.text
                # 删除组跨副本
                assert cb.delete("/groups/g1", headers=H()).status_code == 200
                assert ca.get("/groups", headers=H()).json()["groups"] == {}
        finally:
            _close([app_a, app_b])


def test_cluster_schedule_uses_shared_flows_ref(postgres_dsn: str, tmp_path: Path, monkeypatch):
    from phonectl.scheduler.ai_task import fire_schedule

    with isolated_schema(postgres_dsn) as (_schema, dsn):
        monkeypatch.setenv("PHONECTL_POSTGRES_DSN", dsn)
        app_a = _app(monkeypatch, tmp_path, "rep-a", "dev-a")
        try:
            with TestClient(app_a) as ca:
                rs = ca.post("/flows/save", headers=H(), json={
                    "name": "demo", "flow": {"description": "sched", "steps": ["log hi"]}})
                assert rs.status_code == 200, rs.text
                r = ca.post("/schedules", headers=H(), json={
                    "name": "job1", "kind": "flow", "flow": "demo",
                    "device_id": "dev-a", "cron": "0 * * * *"})
                assert r.status_code == 200, r.text
                jobs = ca.get("/schedules", headers=H()).json()["schedules"]
                job = next(x for x in jobs if x["name"] == "job1")
                assert job["flows"] == "cfg:master"
                # 调度触发：从 ConfigStore 读共享 flows 运行成功
                res = fire_schedule(app_a.state.phonectl.cfg, job, ai_state=app_a.state.phonectl)
                assert res.ok is True, res.error
        finally:
            _close([app_a])


def test_cluster_ui_templates_shared(postgres_dsn: str, tmp_path: Path, monkeypatch):
    with isolated_schema(postgres_dsn) as (_schema, dsn):
        monkeypatch.setenv("PHONECTL_POSTGRES_DSN", dsn)
        app_a = _app(monkeypatch, tmp_path, "rep-a", "dev-a")
        app_b = _app(monkeypatch, tmp_path, "rep-b", "dev-b")
        try:
            with TestClient(app_a) as ca, TestClient(app_b) as cb:
                r = ca.post("/ui-templates", headers=H(), json={
                    "id": "tpl-cluster", "name": "集群模板", "html": "<b>hi</b>", "css": "b{}", "js": ""})
                assert r.status_code == 200, r.text
                assert r.json()["id"] == "tpl-cluster"
                lst = cb.get("/ui-templates", headers=H()).json()["templates"]
                assert any(x["id"] == "tpl-cluster" and x["name"] == "集群模板" for x in lst)
                got = cb.get("/ui-templates/tpl-cluster", headers=H())
                assert got.status_code == 200 and got.json()["html"] == "<b>hi</b>"
                # 非法 id 400；未知 404；删除跨副本
                assert cb.get("/ui-templates/bad/id", headers=H()).status_code == 404
                assert ca.post("/ui-templates", headers=H(), json={"id": "bad/id", "name": "x", "html": ""}).status_code == 400
                assert ca.get("/ui-templates/nope", headers=H()).status_code == 404
                assert cb.delete("/ui-templates/tpl-cluster", headers=H()).status_code == 200
                assert ca.get("/ui-templates/tpl-cluster", headers=H()).status_code == 404
                assert cb.delete("/ui-templates/tpl-cluster", headers=H()).status_code == 404
        finally:
            _close([app_a, app_b])
