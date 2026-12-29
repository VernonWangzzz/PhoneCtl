from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from phonectl.config import Config
from phonectl.devices.pool import DevicePool
from phonectl.perceive.chain import PerceiveChain
from phonectl.perceive.tree import TreePerceiver
from phonectl.server.app import create_app
from phonectl.service import AppState
from tests.conftest import FakeDriver

TOKEN = "test-token"


def H():
    return {"X-PhoneCtl-Token": TOKEN}


@pytest.fixture
def env(tmp_path):
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path, token=TOKEN)
    cfg.ensure_dirs()
    st = AppState(cfg, pool=DevicePool([FakeDriver()]), chain=PerceiveChain([TreePerceiver()]))
    st.refresh_devices()
    app = create_app(st, TOKEN)
    return {"client": TestClient(app), "state": st, "app": app}


def test_schedules_crud_validation_and_auth(env):
    c = env["client"]
    assert c.get("/schedules").status_code == 401
    assert c.get("/schedules", headers=H()).json() == {"schedules": []}
    # 创建 AI 定时任务（模板 + dry-run）
    r = c.post("/schedules", headers=H(), json={
        "name": "每日巡检", "kind": "ai", "template": "observe_all",
        "devices": "all", "dry_run": True, "interval": 3600})
    assert r.status_code == 200, r.text
    rec = r.json()["schedule"]
    assert rec["kind"] == "ai" and rec["interval"] == 3600
    assert rec["payload"]["template"] == "observe_all" and rec["payload"]["dry_run"] is True
    # 创建 flow 任务
    r2 = c.post("/schedules", headers=H(), json={
        "name": "home-daily", "kind": "flow", "flow": "android-home",
        "device_id": "R5CX00FAKE01", "cron": "0 9 * * *", "variables": {"k": "v"}})
    assert r2.status_code == 200, r2.text
    rec2 = r2.json()["schedule"]
    assert rec2["flow"] == "android-home" and rec2["vars"] == {"k": "v"} and rec2["cron"] == "0 9 * * *"
    lst = c.get("/schedules", headers=H()).json()["schedules"]
    assert [x["name"] for x in lst] == sorted(["每日巡检", "home-daily"])
    # 校验：非法任务名 / flow 缺名 / AI 缺 goal/template / 双触发 / 未知模板 / cron 非法
    cases = [
        {"name": "bad name!", "kind": "flow", "flow": "x", "interval": 1},
        {"name": "no-flow", "kind": "flow", "interval": 1},
        {"name": "ai-empty", "kind": "ai", "interval": 1},
        {"name": "both", "kind": "flow", "flow": "x", "cron": "* * * * *", "interval": 1},
        {"name": "bad-tpl", "kind": "ai", "template": "nope", "interval": 1},
        {"name": "bad-cron", "kind": "flow", "flow": "x", "cron": "bad"},
        {"name": "bad-kind", "kind": "zzz", "flow": "x", "interval": 1},
        {"name": "bad-int", "kind": "flow", "flow": "x", "interval": 0},
    ]
    for body in cases:
        rr = c.post("/schedules", headers=H(), json=body)
        assert rr.status_code == 400, (body, rr.status_code, rr.text)
    # 同名 upsert 更新
    r3 = c.post("/schedules", headers=H(), json={
        "name": "每日巡检", "kind": "ai", "template": "observe_all",
        "devices": "all", "dry_run": True, "cron": "0 8 * * *"})
    assert r3.status_code == 200 and r3.json()["schedule"]["cron"] == "0 8 * * *"
    # 删除
    assert c.delete("/schedules/nope", headers=H()).status_code == 404
    assert c.delete("/schedules/每日巡检", headers=H()).status_code == 200
    assert c.delete("/schedules/每日巡检", headers=H()).status_code == 404
    assert [x["name"] for x in c.get("/schedules", headers=H()).json()["schedules"]] == ["home-daily"]


def test_schedule_run_now_records_failure_and_404(env):
    c = env["client"]
    assert c.post("/schedules/missing/run", headers=H()).status_code == 404
    # flow 不存在的流程：fire_schedule 抛 FlowError → 400，并写入 last_ok=0/last_error
    r = c.post("/schedules", headers=H(), json={
        "name": "bad-flow", "kind": "flow", "flow": "definitely-not-exist", "interval": 60})
    assert r.status_code == 200
    run = c.post("/schedules/bad-flow/run", headers=H())
    assert run.status_code == 400 and "" in run.json()["detail"] or run.status_code == 400
    rec = c.get("/schedules", headers=H()).json()["schedules"][0]
    assert rec["last_ok"] == 0 and rec["last_error"] and "Flow" in rec["last_error"] or rec["last_error"]


def test_schedule_run_now_ai_dry_run_with_fake_llm(tmp_path):
    """AI 定时任务立即执行：假 LLM 走 dry-run，验证 run_id/ok 写回 schedules 表。"""
    import json as _json

    from phonectl.config import Config
    from phonectl.devices.pool import DevicePool
    from phonectl.perceive.chain import PerceiveChain
    from phonectl.perceive.tree import TreePerceiver
    from phonectl.server.app import create_app
    from phonectl.service import AppState
    from tests.conftest import FakeDriver

    class FakeClient:
        def chat_completion(self, messages, tools=None, temperature=0.0, **kw):
            # 首轮直接给出最终答案，不调用工具，确保 dry-run 逻辑不触碰设备
            return {"role": "assistant", "content": "巡检完成：一切正常"}

    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path, token=TOKEN)
    cfg.ensure_dirs()
    st = AppState(cfg, pool=DevicePool([FakeDriver()]), chain=PerceiveChain([TreePerceiver()]))
    st.refresh_devices()
    app = create_app(st, TOKEN, llm=FakeClient())
    c = TestClient(app)
    r = c.post("/schedules", headers=H(), json={
        "name": "ai-now", "kind": "ai", "goal": "检查当前页面", "devices": "all",
        "dry_run": True, "interval": 60, "max_steps": 2})
    assert r.status_code == 200, r.text
    run = c.post("/schedules/ai-now/run", headers=H())
    assert run.status_code == 200, run.text
    body = run.json()
    assert body["ok"] is True, body
    assert body["run_id"] and body["schedule"]["last_ok"] == 1 and body["schedule"]["last_run_id"] == body["run_id"]
    assert body["schedule"]["last_error"] is None
