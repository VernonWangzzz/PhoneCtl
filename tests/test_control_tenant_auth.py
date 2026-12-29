from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from phonectl.config import Config
from phonectl.devices.pool import DevicePool
from phonectl.perceive.chain import PerceiveChain
from phonectl.perceive.tree import TreePerceiver
from phonectl.server.app import create_app
from phonectl.service import AppState
from services.cloud.tenant_store import TenantStore
from tests.conftest import FakeDriver

TOKEN = "master-token"


@pytest.fixture
def env(tmp_path: Path):
    ts = TenantStore(tmp_path / "tenants.db")
    t = ts.create_tenant("客户甲", max_devices=2)
    ts.bind_device(t["id"], "fake-1")
    ts.bind_device(t["id"], "android-abc")
    k_dev = ts.create_key(t["id"], role="operator", scopes=["devices"])["key"]
    k_all = ts.create_key(t["id"], role="operator", scopes=[])["key"]
    k_view = ts.create_key(t["id"], role="viewer", scopes=["devices"])["key"]
    t2 = ts.create_tenant("客户乙", max_devices=1)
    k_other = ts.create_key(t2["id"], role="operator", scopes=[])["key"]
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path, token=TOKEN)
    cfg.ensure_dirs()
    st = AppState(cfg, pool=DevicePool([FakeDriver("fake-1"), FakeDriver("fake-2")]),
                  chain=PerceiveChain([TreePerceiver()]))
    st.refresh_devices()
    app = create_app(st, TOKEN, tenant_store=ts)
    return {"client": TestClient(app), "app": app, "ts": ts, "t": t, "t2": t2, "state": st,
            "k_dev": k_dev, "k_all": k_all, "k_view": k_view, "k_other": k_other}


def test_device_list_and_ownership_isolation(env):
    c = env["client"]
    # master 不受影响：看到全部设备
    all_devs = c.get("/devices", headers={"X-PhoneCtl-Token": TOKEN}).json()
    assert {d["id"] for d in all_devs} == {"fake-1", "fake-2"}
    # 租户只看绑定设备
    devs = c.get("/devices", headers={"X-API-Key": env["k_dev"]}).json()
    assert [d["id"] for d in devs] == ["fake-1"]
    # 另一租户无绑定设备
    assert c.get("/devices", headers={"X-API-Key": env["k_other"]}).json() == []
    # 自有设备可操作
    assert c.get("/devices/fake-1/observe", headers={"X-API-Key": env["k_dev"]}).status_code == 200
    tap = c.post("/devices/fake-1/tap", headers={"X-API-Key": env["k_dev"]}, json={"x": 0.5, "y": 0.5})
    assert tap.status_code == 200, tap.text
    # 未绑定设备一律 403（GET/POST/SSE stream/别名/群组）
    for method, path in [("get", "/devices/fake-2/observe"), ("post", "/devices/fake-2/tap"),
                         ("get", "/devices/fake-2/stream"), ("put", "/devices/fake-2/alias"),
                         ("get", "/devices/fake-2/screenshot")]:
        r = getattr(c, method)(path, headers={"X-API-Key": env["k_dev"]},
                               **({"json": {"x": 0.5, "y": 0.5, "norm": True}} if method == "post"
                                  else {"json": {"alias": "x"}} if method == "put" else {}))
        assert r.status_code == 403 and "device_forbidden" in r.text, (method, path, r.status_code, r.text)
    # 另一租户不能碰 fake-1
    r = c.get("/devices/fake-1/observe", headers={"X-API-Key": env["k_other"]})
    assert r.status_code == 403 and "device_forbidden" in r.text
    # pck_ key 放在 X-PhoneCtl-Token 或 ?api_key= 也可鉴权
    assert c.get("/devices", headers={"X-PhoneCtl-Token": env["k_dev"]}).json()[0]["id"] == "fake-1"
    assert c.get(f"/devices/fake-1/observe?api_key={env['k_dev']}").status_code == 200


def test_tenant_scopes_roles_blocked_routes_and_revocation(env):
    c = env["client"]
    # scopes 限制：只有 devices scope 不能访问 flows；空 scopes 不限制
    r = c.get("/flows", headers={"X-API-Key": env["k_dev"]})
    assert r.status_code == 403 and "missing_scope:flows" in r.text
    rf = c.get("/flows", headers={"X-API-Key": env["k_all"]})
    assert rf.status_code != 403 and rf.status_code in (200, 400, 404), rf.status_code
    # viewer 只读
    assert c.get("/devices", headers={"X-API-Key": env["k_view"]}).status_code == 200
    rv = c.post("/devices/fake-1/tap", headers={"X-API-Key": env["k_view"]}, json={"x": 0.5, "y": 0.5})
    assert rv.status_code == 403 and "readonly_role" in rv.text
    # `GET /remote/agents` 已按绑定过滤开放（scope=scripts）；`GET /agents` 已按绑定过滤开放
    rr = c.get("/remote/agents", headers={"X-API-Key": env["k_dev"]})
    assert rr.status_code == 403 and "missing_scope:scripts" in rr.text
    assert c.get("/remote/agents", headers={"X-API-Key": env["k_all"]}).json() == []
    rag = c.get("/agents", headers={"X-API-Key": env["k_all"]})
    assert rag.status_code == 200 and rag.json() == {"agents": []}
    # /api/chat：已开放但目标设备必须属于租户；scope=ai 必需
    rchat = c.post("/api/chat", headers={"X-API-Key": env["k_all"]}, json={"goal": "hi", "device_id": "fake-2"})
    assert rchat.status_code == 403 and "device_forbidden" in rchat.text
    rchat_all = c.post("/api/chat", headers={"X-API-Key": env["k_all"]}, json={"goal": "hi", "devices": "all"})
    assert rchat_all.status_code == 403 and "device_forbidden" in rchat_all.text
    rchat_scope = c.post("/api/chat", headers={"X-API-Key": env["k_dev"]}, json={"goal": "hi", "device_id": "fake-1"})
    assert rchat_scope.status_code == 403 and "missing_scope:ai" in rchat_scope.text
    # 通过归属校验后进入业务校验（未知模板 → 400），不触发 LLM
    rchat_ok = c.post("/api/chat", headers={"X-API-Key": env["k_all"]},
                      json={"goal": "hi", "template": "__nope__", "device_id": "fake-1"})
    assert rchat_ok.status_code == 400 and "未知模板" in rchat_ok.text
    # Agent：绑定 agent_id 可通过归属检查（未注册 → 404 而不是 403）
    ra = c.get("/agents/android-abc", headers={"X-API-Key": env["k_all"]})
    assert ra.status_code == 404
    ra2 = c.get("/agents/android-other", headers={"X-API-Key": env["k_all"]})
    assert ra2.status_code == 403 and "device_forbidden" in ra2.text
    # scopes 含 scripts 时可访问已绑定 agent
    k_scripts = env["ts"].create_key(env["t"]["id"], role="operator", scopes=["scripts"])["key"]
    assert c.get("/agents/android-abc", headers={"X-API-Key": k_scripts}).status_code == 404
    assert c.get("/devices/fake-1/observe", headers={"X-API-Key": k_scripts}).status_code == 403
    # 假 key 401
    bad = c.get("/devices", headers={"X-API-Key": "pck_bad_bad"})
    assert bad.status_code == 401
    # 吊销 key 后 401
    kid = env["ts"].list_keys(env["t"]["id"])[0]["key_id"]
    env["ts"].revoke_key(kid)
    assert c.get("/devices", headers={"X-API-Key": env["k_dev"]}).status_code == 401
    # master token 即使租户表存在也不受上述 403 影响
    assert c.get("/api/chat", headers={"X-PhoneCtl-Token": TOKEN}).status_code in (404, 405, 422, 200)
    assert c.get("/agents", headers={"X-PhoneCtl-Token": TOKEN}).status_code == 200


def test_tenant_schedules_namespaced_and_device_scoped(env):
    c = env["client"]
    tid = env["t"]["id"]
    ka, kd = env["k_all"], env["k_dev"]
    # scope 必需 ai
    assert c.get("/schedules", headers={"X-API-Key": kd}).status_code == 403
    # 建 AI 定时任务：devices=all 被解析为明确绑定的 id 集合
    r = c.post("/schedules", headers={"X-API-Key": ka}, json={
        "name": "mine", "kind": "ai", "template": "observe_all",
        "devices": "all", "dry_run": True, "interval": 60})
    assert r.status_code == 200, r.text
    rec = r.json()["schedule"]
    assert rec["name"] == "mine"
    assert rec["payload"]["devices"] == {"mode": "ids", "device_ids": ["android-abc", "fake-1"]}
    # master 看到原始命名空间名；本租户看到短名；其他租户看不到
    master = c.get("/schedules", headers={"X-PhoneCtl-Token": TOKEN}).json()["schedules"]
    assert [x["name"] for x in master] == [f"tenant-{tid}-mine"]
    assert [x["name"] for x in c.get("/schedules", headers={"X-API-Key": ka}).json()["schedules"]] == ["mine"]
    assert c.get("/schedules", headers={"X-API-Key": env["k_other"]}).json()["schedules"] == []
    # 越权设备/不支持的选择器被拒
    for devices, code in [("fake-2", 403), ({"mode": "ids", "device_ids": ["fake-1", "fake-2"]}, 403),
                          ("group:anything", 400), ({"mode": "group", "name": "x"}, 400),
                          ({"mode": "ids", "device_ids": []}, 400), (123, 400)]:
        rr = c.post("/schedules", headers={"X-API-Key": ka}, json={
            "name": "bad", "kind": "ai", "template": "observe_all", "devices": devices, "interval": 60})
        assert rr.status_code == code, (devices, rr.status_code, rr.text)
    # flow 任务必须指定本租户绑定设备
    rf0 = c.post("/schedules", headers={"X-API-Key": ka}, json={
        "name": "f0", "kind": "flow", "flow": "x", "interval": 60})
    assert rf0.status_code == 400
    rf_bad = c.post("/schedules", headers={"X-API-Key": ka}, json={
        "name": "f1", "kind": "flow", "flow": "x", "device_id": "fake-2", "interval": 60})
    assert rf_bad.status_code == 403 and "device_forbidden" in rf_bad.text
    rf_ok = c.post("/schedules", headers={"X-API-Key": ka}, json={
        "name": "f1", "kind": "flow", "flow": "x", "device_id": "fake-1", "interval": 60})
    assert rf_ok.status_code == 200 and rf_ok.json()["schedule"]["name"] == "f1"
    # 跨租户删除/运行 → 404；本租户可删
    assert c.delete("/schedules/mine", headers={"X-API-Key": env["k_other"]}).status_code == 404
    assert c.post("/schedules/mine/run", headers={"X-API-Key": env["k_other"]}).status_code == 404
    assert c.delete("/schedules/mine", headers={"X-API-Key": ka}).json() == {"ok": True, "name": "mine"}
    assert [x["name"] for x in c.get("/schedules", headers={"X-API-Key": ka}).json()["schedules"]] == ["f1"]
    # master 仍可删租户任务（用原始全名）
    assert c.delete(f"/schedules/tenant-{tid}-f1", headers={"X-PhoneCtl-Token": TOKEN}).status_code == 200


def test_tenant_groups_aliases_and_group_actions_isolated(env):
    c = env["client"]
    ka, kd, ko = env["k_all"], env["k_dev"], env["k_other"]
    # 初始为空；查 groups 需要 devices scope
    assert c.get("/groups", headers={"X-API-Key": kd}).json() == {"aliases": {}, "groups": {}}
    # 别名写入租户目录：租户可见、master 与另一租户不可见
    ra = c.put("/devices/fake-1/alias", headers={"X-API-Key": kd}, json={"alias": "甲的手机"})
    assert ra.status_code == 200 and ra.json()["alias"] == "甲的手机"
    assert c.get("/devices", headers={"X-API-Key": kd}).json()[0]["alias"] == "甲的手机"
    assert c.get("/groups", headers={"X-API-Key": ka}).json()["aliases"] == {"fake-1": "甲的手机"}
    assert c.get("/groups", headers={"X-PhoneCtl-Token": TOKEN}).json()["aliases"] == {}
    assert c.get("/groups", headers={"X-API-Key": ko}).json()["aliases"] == {}
    # 分组 CRUD 隔离：越权设备拒绝
    r_bad = c.put("/groups/坏组", headers={"X-API-Key": ka}, json={"device_ids": ["fake-2"]})
    assert r_bad.status_code == 403 and "device_forbidden" in r_bad.text
    r = c.put("/groups/组B", headers={"X-API-Key": ka}, json={"device_ids": ["fake-1"]})
    assert r.status_code == 200 and r.json()["device_ids"] == ["fake-1"]
    # append 中混入越权设备也拒绝
    assert c.put("/groups/组B", headers={"X-API-Key": ka},
                 json={"device_ids": ["fake-2"], "append": True}).status_code == 403
    assert c.get("/groups", headers={"X-API-Key": ka}).json()["groups"] == {"组B": ["fake-1"]}
    assert c.get("/groups", headers={"X-PhoneCtl-Token": TOKEN}).json()["groups"] == {}
    assert c.get("/groups", headers={"X-API-Key": ko}).json()["groups"] == {}
    # master 同名分组不冲突
    assert c.put("/groups/组B", headers={"X-PhoneCtl-Token": TOKEN},
                 json={"device_ids": ["fake-2"]}).status_code == 200
    assert c.get("/groups", headers={"X-PhoneCtl-Token": TOKEN}).json()["groups"] == {"组B": ["fake-2"]}
    assert c.get("/groups", headers={"X-API-Key": ka}).json()["groups"] == {"组B": ["fake-1"]}
    # 群控动作：用租户自己的保存分组（不传 device_ids）操作自有设备
    act = c.post("/groups/组B/actions", headers={"X-API-Key": ka},
                 json={"device_ids": [], "action": "tap", "params": {"x": 0.5, "y": 0.5}, "jitter_ms": 0})
    assert act.status_code == 200, act.text
    res = {r["device_id"]: r["ok"] for r in act.json()["results"]}
    assert res == {"fake-1": True}
    # 显式 device_ids 越权 → 403
    act_bad = c.post("/groups/组B/actions", headers={"X-API-Key": ka},
                     json={"device_ids": ["fake-2"], "action": "tap", "params": {"x": 0.5, "y": 0.5}, "jitter_ms": 0})
    assert act_bad.status_code == 403 and "device_forbidden" in act_bad.text
    # 群控脚本：需要 scripts scope；有 scope 时按租户分组解析（fake-1 非 Agent → 400）
    sc = c.post("/groups/组B/scripts/run", headers={"X-API-Key": kd}, json={"source": "1"})
    assert sc.status_code == 403 and "missing_scope:scripts" in sc.text
    sc2 = c.post("/groups/组B/scripts/run", headers={"X-API-Key": ka}, json={"source": "1"})
    assert sc2.status_code == 400 and "Agent" in sc2.text
    # 另一租户看不到/删不到组
    assert c.delete("/groups/组B", headers={"X-API-Key": ko}).status_code == 404
    assert c.delete("/groups/组B", headers={"X-API-Key": ka}).json() == {"ok": True, "name": "组B"}
    assert c.get("/groups", headers={"X-API-Key": ka}).json()["groups"] == {}


def test_tenant_flows_isolated_no_path_escape_and_run_guards(env):
    import time

    c = env["client"]
    ka, kd, ko = env["k_all"], env["k_dev"], env["k_other"]
    # flows scope 校验
    assert c.get("/flows", headers={"X-API-Key": kd}).status_code == 403
    assert "missing_scope:flows" in c.get("/flows", headers={"X-API-Key": kd}).text
    # 租户初始无 flows 文件 → 空列表；master 仍读共享文件（未配置时 400）
    assert c.get("/flows", headers={"X-API-Key": ka}).json() == {"flows": []}
    # 禁止自定义 flows 路径（防路径穿越/越权读写）
    for method, path, kw in [
        ("get", "/flows?flows=/etc/passwd", {}),
        ("post", "/flows/save", {"json": {"name": "x", "flow": {"steps": ["tap Menu"]}, "flows": "/tmp/evil-flows.json"}}),
    ]:
        r = getattr(c, method)(path, headers={"X-API-Key": ka}, **kw)
        assert r.status_code == 400 and "不支持自定义 flows 路径" in r.text, (path, r.status_code, r.text)
    # 保存租户自己的流程
    saved = c.post("/flows/save", headers={"X-API-Key": ka}, json={
        "name": "t1", "flow": {"description": "租户流程", "steps": ["tap Menu"]}})
    assert saved.status_code == 200, saved.text
    assert saved.json()["path"] == "tenant"
    listed = c.get("/flows", headers={"X-API-Key": ka}).json()["flows"]
    assert [f["name"] for f in listed] == ["t1"] and listed[0]["steps"] == 1
    got = c.get("/flows/t1", headers={"X-API-Key": ka}).json()
    assert got["name"] == "t1" and got["path"] == "tenant" and got["flow"]["steps"] == ["tap Menu"]
    # master 看不到租户流程
    assert c.get("/flows/t1", headers={"X-PhoneCtl-Token": TOKEN}).status_code == 404
    # 其他租户看不到（独立空目录）
    assert c.get("/flows", headers={"X-API-Key": ko}).json() == {"flows": []}
    # 运行：越权设备拒绝；自有设备可运行
    r_bad = c.post("/flows/t1/run", headers={"X-API-Key": ka}, json={"device_id": "fake-2"})
    assert r_bad.status_code == 403 and "device_forbidden" in r_bad.text
    r_bad2 = c.post("/flows/t1/run", headers={"X-API-Key": ka}, json={"device_id": "fake-1", "flows": "/etc/passwd"})
    assert r_bad2.status_code == 400
    started = c.post("/flows/t1/run", headers={"X-API-Key": ka}, json={"device_id": "fake-1"})
    assert started.status_code == 200, started.text
    run_id = started.json()["run_id"]
    # 本租户可读状态；其他租户读同一 run 被 403（handle 设备不属于它）
    assert c.get(f"/runs/{run_id}", headers={"X-API-Key": ka}).status_code == 200
    r_other = c.get(f"/runs/{run_id}", headers={"X-API-Key": ko})
    assert r_other.status_code == 403 and "device_forbidden" in r_other.text
    assert c.get(f"/runs/{run_id}/report.md", headers={"X-API-Key": ko}).status_code == 403
    assert c.get("/runs/does-not-exist", headers={"X-API-Key": ka}).status_code == 404
    for _ in range(50):
        st = c.get(f"/runs/{run_id}", headers={"X-API-Key": ka}).json()
        if st.get("state") != "running":
            break
        time.sleep(0.05)
    # 群控 run 使用租户流程库
    c.put("/groups/流程组", headers={"X-API-Key": ka}, json={"device_ids": ["fake-1"]})
    gr = c.post("/groups/流程组/run", headers={"X-API-Key": ka}, json={"flow": "t1", "jitter_ms": 0})
    assert gr.status_code == 200, gr.text
    assert gr.json()["ok"] == 1
    # 租户流程定时任务记录租户 flows 路径并拒绝自定义路径
    sch = c.post("/schedules", headers={"X-API-Key": ka}, json={
        "name": "ft", "kind": "flow", "flow": "t1", "device_id": "fake-1", "interval": 60})
    assert sch.status_code == 200, sch.text
    assert sch.json()["schedule"]["flows"].endswith("flows.json")
    sch_bad = c.post("/schedules", headers={"X-API-Key": ka}, json={
        "name": "ft2", "kind": "flow", "flow": "t1", "device_id": "fake-1", "interval": 60, "flows": "/tmp/x.json"})
    assert sch_bad.status_code == 400 and "不支持自定义 flows 路径" in sch_bad.text


def test_tenant_ui_templates_isolated_and_auth_required(env):
    c = env["client"]
    ka, kd, ko = env["k_all"], env["k_dev"], env["k_other"]
    # 新增鉴权：无 token 401
    assert c.get("/ui-templates").status_code == 401
    assert c.post("/ui-templates", json={"name": "x", "html": ""}).status_code == 401
    assert c.delete("/ui-templates/tpl-x").status_code == 401
    # 租户创建/读取/列表
    r = c.post("/ui-templates", headers={"X-API-Key": kd}, json={
        "name": "甲模板", "html": "<b>hi</b>", "css": "b{color:red}", "js": "console.log(1)",
        "width": 600, "height": 500})
    assert r.status_code == 200, r.text
    tid = r.json()["id"]
    assert tid.startswith("tpl-")
    lst = c.get("/ui-templates", headers={"X-API-Key": kd}).json()["templates"]
    assert [t["id"] for t in lst] == [tid] and lst[0]["name"] == "甲模板"
    got = c.get(f"/ui-templates/{tid}", headers={"X-API-Key": ka}).json()
    assert got["html"] == "<b>hi</b>" and got["width"] == 600
    # master 与另一租户看不到、删不到
    assert c.get("/ui-templates", headers={"X-PhoneCtl-Token": TOKEN}).json()["templates"] == []
    assert c.get(f"/ui-templates/{tid}", headers={"X-PhoneCtl-Token": TOKEN}).status_code == 404
    assert c.get("/ui-templates", headers={"X-API-Key": ko}).json()["templates"] == []
    assert c.delete(f"/ui-templates/{tid}", headers={"X-API-Key": ko}).status_code == 404
    # 同名幂等覆盖/删除只影响租户自己的
    r2 = c.post("/ui-templates", headers={"X-PhoneCtl-Token": TOKEN},
                json={"id": tid, "name": "master同id", "html": "<i>m</i>"})
    assert r2.status_code == 200
    assert c.get(f"/ui-templates/{tid}", headers={"X-PhoneCtl-Token": TOKEN}).json()["name"] == "master同id"
    assert c.get(f"/ui-templates/{tid}", headers={"X-API-Key": ka}).json()["name"] == "甲模板"
    assert c.delete(f"/ui-templates/{tid}", headers={"X-API-Key": ka}).json()["ok"] is True
    assert c.get(f"/ui-templates/{tid}", headers={"X-API-Key": ka}).status_code == 404
    assert c.get(f"/ui-templates/{tid}", headers={"X-PhoneCtl-Token": TOKEN}).json()["name"] == "master同id"
    # scope：仅有 scripts 的 key 缺 devices → 403；viewer 只读
    ks = env["ts"].create_key(env["t"]["id"], role="operator", scopes=["scripts"])["key"]
    assert c.get("/ui-templates", headers={"X-API-Key": ks}).status_code == 403
    assert "missing_scope:devices" in c.get("/ui-templates", headers={"X-API-Key": ks}).text
    assert c.get("/ui-templates", headers={"X-API-Key": env["k_view"]}).status_code == 200
    rv = c.post("/ui-templates", headers={"X-API-Key": env["k_view"]}, json={"name": "v", "html": ""})
    assert rv.status_code == 403 and "readonly_role" in rv.text


def test_tenant_concurrency_quota_leases(env):
    import time

    c = env["client"]
    ka = env["k_all"]
    # 租户流程：sleep 1.5s 后点击（用于占住并发租约）
    saved = c.post("/flows/save", headers={"X-API-Key": ka}, json={
        "name": "slow", "flow": {"description": "慢流程", "steps": ["sleep 1.5", "tap Menu"]}})
    assert saved.status_code == 200, saved.text
    first = c.post("/flows/slow/run", headers={"X-API-Key": ka}, json={"device_id": "fake-1"})
    assert first.status_code == 200, first.text
    run_id = first.json()["run_id"]
    # 该租户 max_concurrency=1：并发第二个 run 立即 429
    second = c.post("/flows/slow/run", headers={"X-API-Key": ka}, json={"device_id": "fake-1"})
    assert second.status_code == 429, second.text
    assert second.json()["detail"]["code"] == "concurrency_limit_reached"
    assert second.json()["detail"]["limit"] == 1
    # 共享 SQLite 租约：另一个 app 实例（模拟多 worker/调度进程）同样被 429
    c2 = TestClient(create_app(env["state"], TOKEN, tenant_store=env["ts"]))
    shared = c2.post("/flows/slow/run", headers={"X-API-Key": ka}, json={"device_id": "fake-1"})
    assert shared.status_code == 429 and shared.json()["detail"]["code"] == "concurrency_limit_reached"
    # 跨端点同样受限：群控动作在当前租约未释放时也 429
    act = c.post("/groups/并发组/actions", headers={"X-API-Key": ka},
                 json={"device_ids": ["fake-1"], "action": "tap", "params": {"x": 0.5, "y": 0.5}, "jitter_ms": 0})
    assert act.status_code == 429 and act.json()["detail"]["code"] == "concurrency_limit_reached"
    # 等第一次 run 完成释放租约后，可再次运行
    for _ in range(80):
        st = c.get(f"/runs/{run_id}", headers={"X-API-Key": ka}).json()
        if st.get("state") != "running":
            break
        time.sleep(0.05)
    assert st.get("state") != "running"
    # 等 quota watcher 线程释放（done 已 set，稍等调度）
    ok = False
    for _ in range(40):
        third = c.post("/flows/slow/run", headers={"X-API-Key": ka}, json={"device_id": "fake-1"})
        if third.status_code == 200:
            ok = True
            run3 = third.json()["run_id"]
            break
        assert third.status_code == 429, third.text
        time.sleep(0.05)
    assert ok, "租约未在 run 完成后释放"
    # 收尾：等第三个 run 结束，避免后台线程影响后续测试
    for _ in range(80):
        st3 = c.get(f"/runs/{run3}", headers={"X-API-Key": ka}).json()
        if st3.get("state") != "running":
            break
        time.sleep(0.05)
    # 另一租户独立配额不受影响（其并发上限=1 且当前空闲；无设备绑定 → 403 而不是 429）
    oth = c.post("/flows/slow/run", headers={"X-API-Key": env["k_other"]}, json={"device_id": "fake-1"})
    assert oth.status_code == 403 and "device_forbidden" in oth.text


def test_tenant_recording_isolated_and_name_validated(env):
    c = env["client"]
    ka, kd, kv, ko = env["k_all"], env["k_dev"], env["k_view"], env["k_other"]
    # viewer 只读
    assert c.post("/record/start", headers={"X-API-Key": kv}).status_code == 403
    # 租户开始录制；master 与其他租户不处于录制态
    assert c.post("/record/start", headers={"X-API-Key": kd}).status_code == 200
    assert c.post("/devices/fake-1/tap", headers={"X-API-Key": kd}, json={"x": 0.5, "y": 0.5}).status_code == 200
    assert c.get("/devices/fake-1/observe", headers={"X-API-Key": kd}).status_code == 200
    st = c.get("/record/status", headers={"X-API-Key": kd}).json()
    assert st["recording"] is True and len(st["steps"]) >= 2
    assert c.get("/record/status", headers={"X-API-Key": ka}).json()["recording"] is True
    assert c.get("/record/status", headers={"X-API-Key": ko}).json()["recording"] is False
    assert c.get("/record/status", headers={"X-PhoneCtl-Token": TOKEN}).json()["recording"] is False
    # 非法名称（路径穿越）拒绝，且不写文件
    bad = c.post("/record/stop", headers={"X-API-Key": kd}, json={"name": "../evil"})
    assert bad.status_code == 400 and "不合法" in bad.text
    assert c.get("/flows", headers={"X-API-Key": ka}).json() == {"flows": []}
    # 重新录一段并保存 → 进入租户 flows.json
    assert c.post("/record/start", headers={"X-API-Key": kd}).status_code == 200
    assert c.post("/devices/fake-1/tap", headers={"X-API-Key": kd}, json={"x": 0.5, "y": 0.5}).status_code == 200
    saved = c.post("/record/stop", headers={"X-API-Key": kd}, json={"name": "rec1"})
    assert saved.status_code == 200, saved.text
    assert saved.json()["path"] == "tenant"
    assert saved.json()["flow"]["name"] == "rec1" and saved.json()["flow"]["steps"]
    flows = c.get("/flows", headers={"X-API-Key": ka}).json()["flows"]
    assert [f["name"] for f in flows] == ["rec1"]
    assert c.get("/flows", headers={"X-API-Key": ko}).json() == {"flows": []}
    assert c.get("/flows/rec1", headers={"X-PhoneCtl-Token": TOKEN}).status_code == 404
    # master 录制名称同样校验，防 profiles_dir 路径穿越
    assert c.post("/record/start", headers={"X-PhoneCtl-Token": TOKEN}).status_code == 200
    badm = c.post("/record/stop", headers={"X-PhoneCtl-Token": TOKEN}, json={"name": "../../escape"})
    assert badm.status_code == 400 and "不合法" in badm.text


def test_control_quota_auto_renew_long_run(env, monkeypatch):
    import time

    monkeypatch.setenv("PHONECTL_TENANT_LEASE_TTL", "0.5")
    c = env["client"]
    ka = env["k_all"]
    saved = c.post("/flows/save", headers={"X-API-Key": ka}, json={
        "name": "long", "flow": {"description": "长流程", "steps": ["sleep 1.2", "tap Menu"]}})
    assert saved.status_code == 200, saved.text
    first = c.post("/flows/long/run", headers={"X-API-Key": ka}, json={"device_id": "fake-1"})
    assert first.status_code == 200, first.text
    run_id = first.json()["run_id"]
    try:
        time.sleep(0.8)  # 超过 TTL 0.5s，但租约被自动续期
        second = c.post("/flows/long/run", headers={"X-API-Key": ka}, json={"device_id": "fake-1"})
        assert second.status_code == 429 and second.json()["detail"]["code"] == "concurrency_limit_reached"
        # 租约仍只有 1 个（续租不是重建）
        assert len(env["ts"].active_leases(env["t"]["id"])) == 1
    finally:
        for _ in range(60):
            st = c.get(f"/runs/{run_id}", headers={"X-API-Key": ka}).json()
            if st.get("state") != "running":
                break
            time.sleep(0.05)
    # 等 watcher 释放
    ok = False
    for _ in range(40):
        if env["ts"].active_leases(env["t"]["id"]) == []:
            ok = True
            break
        time.sleep(0.05)
    assert ok, "run 完成后租约未释放"
    third = c.post("/flows/long/run", headers={"X-API-Key": ka}, json={"device_id": "fake-1"})
    assert third.status_code == 200
    # 收尾等第三个 run 完成
    run3 = third.json()["run_id"]
    for _ in range(60):
        st3 = c.get(f"/runs/{run3}", headers={"X-API-Key": ka}).json()
        if st3.get("state") != "running":
            break
        time.sleep(0.05)


def test_tenant_remote_agents_filtered_and_ownership(env):
    c = env["client"]
    ka, kd = env["k_all"], env["k_dev"]
    tid = env["t"]["id"]
    registry = env["app"].state.remote

    async def dummy_send(text):
        return None

    registry.register("ra-1", "主机A", dummy_send, [
        {"id": "fake-1", "platform": "ios"}, {"id": "fake-2", "platform": "ios"}, {"id": "dev-x"}])
    registry.register("ra-2", "主机B", dummy_send, [{"id": "fake-1"}])
    # master 看全部
    mall = c.get("/remote/agents", headers={"X-PhoneCtl-Token": TOKEN}).json()
    assert {a["agent_id"] for a in mall} == {"ra-1", "ra-2"}
    assert len(next(a for a in mall if a["agent_id"] == "ra-1")["devices"]) == 3
    # 租户未绑定远程 agent → 列表空
    assert c.get("/remote/agents", headers={"X-API-Key": ka}).json() == []
    # 绑定 ra-1 后：只看到 ra-1，且 devices 只保留该租户已绑定设备（fake-1；fake-2/dev-x 被过滤）
    env["ts"].bind_remote_agent(tid, "ra-1")
    tlist = c.get("/remote/agents", headers={"X-API-Key": ka}).json()
    assert [a["agent_id"] for a in tlist] == ["ra-1"]
    assert [d["id"] for d in tlist[0]["devices"]] == ["fake-1"]
    # scope：只有 devices 的 key 缺 scripts → 403
    rs = c.get("/remote/agents", headers={"X-API-Key": kd})
    assert rs.status_code == 403 and "missing_scope:scripts" in rs.text
    # 未绑定远程 agent 的调用/devices → 403 remote_agent_forbidden
    rc = c.post("/remote/agents/ra-2/call", headers={"X-API-Key": ka},
                json={"method": "list_devices", "params": {}, "timeout": 1})
    assert rc.status_code == 403 and "remote_agent_forbidden" in rc.text
    rd = c.get("/remote/agents/ra-2/devices", headers={"X-API-Key": ka})
    assert rd.status_code == 403 and "remote_agent_forbidden" in rd.text
    # 已绑定远程 agent，但调用参数里带未绑定设备 → 403 device_forbidden（在真正 remote call 之前）
    rbad = c.post("/remote/agents/ra-1/call", headers={"X-API-Key": ka},
                  json={"method": "observe", "params": {"device_id": "fake-2"}, "timeout": 1})
    assert rbad.status_code == 403 and "device_forbidden" in rbad.text
    rbad2 = c.post("/remote/agents/ra-1/call", headers={"X-API-Key": ka},
                   json={"method": "observe", "params": {"device_ids": ["fake-1", "dev-x"]}, "timeout": 1})
    assert rbad2.status_code == 403 and "device_forbidden" in rbad2.text
    # 解绑后列表为空且调用 403
    assert env["ts"].unbind_remote_agent(tid, "ra-1") is True
    assert c.get("/remote/agents", headers={"X-API-Key": ka}).json() == []
    rc2 = c.post("/remote/agents/ra-1/call", headers={"X-API-Key": ka},
                 json={"method": "list_devices", "params": {}, "timeout": 1})
    assert rc2.status_code == 403 and "remote_agent_forbidden" in rc2.text


def test_tenant_remote_method_allowlist_and_quota(env, monkeypatch):
    monkeypatch.delenv("PHONECTL_TENANT_REMOTE_METHODS", raising=False)
    c = env["client"]
    ka = env["k_all"]
    tid = env["t"]["id"]
    registry = env["app"].state.remote
    calls = []

    async def fail_send(text):
        calls.append(text)
        raise RuntimeError("simulated_offline")

    registry.register("ra-q", "主机Q", fail_send, [])
    assert env["ts"].bind_remote_agent(tid, "ra-q")["agent_id"] == "ra-q"
    # 默认白名单：写操作 run_flow 被拒（即使设备已绑定）
    r = c.post("/remote/agents/ra-q/call", headers={"X-API-Key": ka},
               json={"method": "run_flow", "params": {"device_id": "fake-1"}, "timeout": 5})
    assert r.status_code == 403 and "remote_method_forbidden" in r.text
    assert calls == []
    # 默认白名单内的 observe 通过校验并真正发起远程调用（测试用 send 抛错 → 502）
    r2 = c.post("/remote/agents/ra-q/call", headers={"X-API-Key": ka},
                json={"method": "observe", "params": {"device_id": "fake-1"}, "timeout": 5})
    assert r2.status_code == 502 and "simulated_offline" in r2.text
    assert len(calls) == 1
    # 远程调用占用租户并发租约：外部占住后 observe 直接 429（不会发远程请求）
    ext = env["ts"].acquire_lease(tid, kind="other", ttl=60)
    assert ext["ok"] is True
    r3 = c.post("/remote/agents/ra-q/call", headers={"X-API-Key": ka},
                json={"method": "observe", "params": {"device_id": "fake-1"}, "timeout": 5})
    assert r3.status_code == 429 and r3.json()["detail"]["code"] == "concurrency_limit_reached"
    assert len(calls) == 1
    assert env["ts"].release_lease(ext["lease_id"]) is True
    # 调用异常后租约已释放
    assert env["ts"].active_leases(tid) == []
    # 设备参数越权仍然优先拒绝
    r4 = c.post("/remote/agents/ra-q/call", headers={"X-API-Key": ka},
                json={"method": "observe", "params": {"device_id": "fake-2"}, "timeout": 5})
    assert r4.status_code == 403 and "device_forbidden" in r4.text
    # env 显式放行写方法后 run_flow 通过白名单（随后因离线 502）
    monkeypatch.setenv("PHONECTL_TENANT_REMOTE_METHODS",
                       "list_devices,observe,find,wait_text,screenshot,flows_list,run_flow")
    r5 = c.post("/remote/agents/ra-q/call", headers={"X-API-Key": ka},
                json={"method": "run_flow", "params": {"device_id": "fake-1", "flow": "x"}, "timeout": 5})
    assert r5.status_code == 502 and "simulated_offline" in r5.text
    assert len(calls) == 2
    assert env["ts"].active_leases(tid) == []


def test_tenant_remote_methods_override(env):
    c = env["client"]
    ka = env["k_all"]
    tid = env["t"]["id"]
    registry = env["app"].state.remote

    async def fail_send(text):
        raise RuntimeError("simulated_offline")

    registry.register("ra-m", "主机M", fail_send, [])
    assert env["ts"].bind_remote_agent(tid, "ra-m")["agent_id"] == "ra-m"

    def call(method, params=None):
        return c.post("/remote/agents/ra-m/call", headers={"X-API-Key": ka},
                      json={"method": method, "params": params or {"device_id": "fake-1"}, "timeout": 5})

    # 默认：observe 允许、run_flow 拒绝
    assert call("observe").status_code == 502
    assert call("run_flow").status_code == 403
    # 租户级白名单只允许 list_devices：observe 被拒，list_devices 通过
    env["ts"].update_tenant(tid, remote_methods=["list_devices"])
    r1 = call("observe")
    assert r1.status_code == 403 and "remote_method_forbidden" in r1.text
    assert call("list_devices").status_code == 502
    # 改为允许 run_flow+observe：run_flow 通过，list_devices 被拒
    env["ts"].update_tenant(tid, remote_methods=["observe", "run_flow"])
    assert call("run_flow", {"device_id": "fake-1", "flow": "x"}).status_code == 502
    r2 = call("list_devices", {})
    assert r2.status_code == 403 and "remote_method_forbidden" in r2.text
    # 租户配置优先于 env：env 放行 tap_xy 但租户白名单未含 → 拒绝
    import os
    os.environ["PHONECTL_TENANT_REMOTE_METHODS"] = "tap_xy,observe"
    try:
        assert call("tap_xy").status_code == 403
    finally:
        os.environ.pop("PHONECTL_TENANT_REMOTE_METHODS", None)
    # 清空租户配置 → 回退默认白名单（observe 通过，run_flow 拒绝）
    env["ts"].update_tenant(tid, remote_methods=None)
    assert call("observe").status_code == 502
    assert call("run_flow").status_code == 403
    # master 不受租户白名单影响
    assert c.post("/remote/agents/ra-m/call", headers={"X-PhoneCtl-Token": TOKEN},
                  json={"method": "run_flow", "params": {}, "timeout": 5}).status_code == 502
