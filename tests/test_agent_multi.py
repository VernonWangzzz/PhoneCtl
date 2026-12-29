from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from phonectl.ai.agent import TOOL_SCHEMAS, execute_tool, run_agent
from phonectl.ai.multi import execute_multi_tool
from phonectl.ai.selectors import SelectorError, resolve_devices
from phonectl.config import Config
from phonectl.device_groups import set_group
from phonectl.devices.pool import DevicePool
from phonectl.perceive.chain import PerceiveChain
from phonectl.perceive.tree import TreePerceiver
from phonectl.server.app import create_app
from phonectl.service import AppState
from tests.conftest import FakeDriver


class FakeLlm:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def chat_completion(self, messages, tools=None, temperature=0.0):
        assert tools and any(t["function"]["name"] == "observe" for t in tools)
        assert any(t["function"]["name"] == "tap_text_many" for t in tools)
        self.calls.append(list(messages))
        return self.replies.pop(0) if self.replies else {"role": "assistant", "content": "完成"}


def call(name: str, args: dict, cid: str = "c1"):
    return {"id": cid, "type": "function",
            "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}


@pytest.fixture
def env(tmp_path):
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path)
    cfg.ensure_dirs()
    d1, d2 = FakeDriver("fake-1"), FakeDriver("fake-2")
    state = AppState(cfg, pool=DevicePool([d1, d2]), chain=PerceiveChain([TreePerceiver()]))
    state.refresh_devices()
    return {"state": state, "d1": d1, "d2": d2, "tmp": tmp_path, "cfg": cfg}


def test_selectors_all_group_ids_single_and_limits(env):
    state, tmp = env["state"], env["tmp"]
    assert resolve_devices(state, None, default_ids=["fake-1"]) == ["fake-1"]
    assert resolve_devices(state, "all", default_ids=["fake-1"]) == ["fake-1", "fake-2"]
    set_group(tmp, "工作组", ["fake-2"])
    assert resolve_devices(state, "group:工作组") == ["fake-2"]
    assert resolve_devices(state, {"mode": "group", "name": "工作组"}) == ["fake-2"]
    assert resolve_devices(state, {"mode": "ids", "device_ids": ["fake-2", "fake-1", "fake-2"]}) == ["fake-2", "fake-1"]
    assert resolve_devices(state, {"mode": "single", "device_id": "fake-1"}) == ["fake-1"]
    assert resolve_devices(state, "fake-1,fake-2") == ["fake-1", "fake-2"]
    with pytest.raises(SelectorError):
        resolve_devices(state, "all", max_devices=1)
    with pytest.raises(SelectorError):
        resolve_devices(state, "group:不存在")
    with pytest.raises(SelectorError):
        resolve_devices(state, {"mode": "ids", "device_ids": ["nope"]})
    with pytest.raises(SelectorError):
        resolve_devices(state, {"mode": "bogus"})


def test_multi_tools_list_observe_tap_and_broadcast(env):
    state, d1, d2 = env["state"], env["d1"], env["d2"]
    targets = ["fake-1", "fake-2"]
    ld = execute_multi_tool(state, targets, "list_devices", {})
    assert [d["id"] for d in ld["devices"]] == targets and all(d["selected"] for d in ld["devices"])
    obs = execute_multi_tool(state, targets, "observe_many", {})
    assert obs["ok"] == 2 and all("Menu" in r["screen_text"] for r in obs["devices"])
    # dry-run tap_text_many：定位但不点击
    dry = execute_multi_tool(state, targets, "tap_text_many", {"target": "Menu"}, dry_run=True)
    assert dry["ok"] == 2 and dry["dry_run"] is True
    assert all(r["dry_run"] and r["planned"] == "tap_text" and "bbox" in r for r in dry["results"])
    assert d1.taps == [] and d2.taps == []
    # 真实 tap_text_many
    real = execute_multi_tool(state, targets, "tap_text_many", {"target": "Menu"})
    assert real["ok"] == 2 and len(d1.taps) == 1 and len(d2.taps) == 1
    # 其中一台找不到文字：不盲点且逐台 error
    res = execute_multi_tool(state, targets, "tap_text_many", {"target": "不存在的按钮"})
    assert res["ok"] == 0 and res["failed"] == 2 and len(d1.taps) == 1 and len(d2.taps) == 1
    # broadcast type dry-run 与真实
    bd = execute_tool(state, "fake-1", "broadcast_action", {"action": "type", "text": "hi"},
                      targets=targets, dry_run=True)
    assert bd["ok"] == 2 and bd["dry_run"] is True and d1.typed == [] and d2.typed == []
    bt = execute_tool(state, "fake-1", "broadcast_action", {"action": "type", "text": "hi"}, targets=targets)
    assert bt["ok"] == 2 and d1.typed == ["hi"] and d2.typed == ["hi"]
    bp = execute_tool(state, "fake-1", "broadcast_action", {"action": "press", "key": "home"}, targets=targets)
    assert bp["ok"] == 2 and d1.pressed == ["home"] and d2.pressed == ["home"]
    # 选择器覆盖 targets
    only2 = execute_tool(state, "fake-1", "broadcast_action",
                         {"action": "press", "key": "back", "devices": {"mode": "single", "device_id": "fake-2"}},
                         targets=targets)
    assert only2["total"] == 1 and only2["results"][0]["device_id"] == "fake-2"


def test_single_tool_dry_run_does_not_execute(env):
    state, d1 = env["state"], env["d1"]
    r1 = execute_tool(state, "fake-1", "tap_xy", {"x": 0.5, "y": 0.5}, dry_run=True)
    r2 = execute_tool(state, "fake-1", "type_text", {"text": "x"}, dry_run=True)
    r3 = execute_tool(state, "fake-1", "press", {"key": "home"}, dry_run=True)
    r4 = execute_tool(state, "fake-1", "tap_text", {"target": "Menu"}, dry_run=True)
    assert r1["planned"] == "tap_xy" and r2["planned"] == "type_text" and r3["planned"] == "press"
    assert r4["dry_run"] is True and "bbox" in r4 and "source" in r4
    assert d1.taps == [] and d1.typed == [] and d1.pressed == []


def test_agent_multi_dry_run_and_real_fanout(env):
    state, d1, d2 = env["state"], env["d1"], env["d2"]
    targets = ["fake-1", "fake-2"]
    # dry-run：broadcast tap 不落盘
    llm = FakeLlm([
        {"role": "assistant", "content": "", "tool_calls": [
            call("broadcast_action", {"action": "tap", "x": 0.5, "y": 0.5})]},
        {"role": "assistant", "content": "已规划在 2 台设备点按 (0.5,0.5)。"},
    ])
    events = []
    res = run_agent(state, "fake-1", "点按屏幕中间", llm, targets=targets, dry_run=True, on_event=events.append)
    assert res["ok"] is True and res["dry_run"] is True and res["devices"] == targets
    assert d1.taps == [] and d2.taps == []
    tool_msg = [m for m in llm.calls[1] if m.get("role") == "tool"][0]
    payload = json.loads(tool_msg["content"])
    assert payload["dry_run"] is True and payload["ok"] == 2 and payload["planned"] == {"x": 0.5, "y": 0.5}
    assert [e["type"] for e in events] == ["tool", "answer"]
    rep = Path(res["report"])
    assert rep.exists() and "dry-run" in rep.read_text()
    assert "fake-2" in rep.read_text()
    # 真实多机 tap_text_many + 最终截图证据
    llm2 = FakeLlm([
        {"role": "assistant", "content": "", "tool_calls": [call("tap_text_many", {"target": "Menu"})]},
        {"role": "assistant", "content": "两台都点了 Menu。"},
    ])
    res2 = run_agent(state, "fake-1", "两台设备都点 Menu", llm2, targets=targets)
    assert res2["ok"] is True and len(d1.taps) == 1 and len(d2.taps) == 1
    assert res2["dry_run"] is False
    run = json.loads((Path(res2["report"]).parent / "run.json").read_text())
    assert run["meta"]["devices"] == targets
    assert sum(1 for e in run["entries"] if e.get("op") == "ai:evidence") == 2


def test_chat_api_multi_validation(env):
    cfg = env["cfg"]
    state = env["state"]
    c = TestClient(create_app(state, "t"))
    H = {"X-PhoneCtl-Token": "t"}
    assert c.post("/api/chat", headers=H, json={"goal": "x", "template": "nope"}).status_code == 400
    assert c.post("/api/chat", headers=H, json={}).status_code == 422
    assert c.post("/api/chat", headers=H, json={"goal": ""}).status_code == 422
    assert c.post("/api/chat", headers=H, json={"goal": "x", "devices": "group:不存在"}).status_code == 400
    assert c.post("/api/chat", headers=H, json={"goal": "x", "max_devices": 1, "devices": "all"}).status_code == 400


def test_agent_token_budget_stops_before_executing_tools(env):
    state = env["state"]
    step_usage = {"prompt_tokens": 50, "completion_tokens": 30, "total_tokens": 80}
    replies = [
        {"role": "assistant", "content": "", "tool_calls": [call("observe", {}, "a")], "_usage": step_usage},
        {"role": "assistant", "content": "", "tool_calls": [call("observe", {}, "b")], "_usage": step_usage},
        {"role": "assistant", "content": "不应到达", "_usage": step_usage},
    ]
    llm = FakeLlm(replies)
    events = []
    res = run_agent(state, "fake-1", "观察", llm, max_steps=5, max_tokens=100, on_event=events.append)
    assert res["ok"] is False and "token_budget_exceeded" in (res["reason"] or "")
    assert res["steps"] == 2 and res["tokens_used"] == 160
    # 第 1 步执行了 observe，第 2 步超预算未执行任何工具
    tool_events = [e for e in events if e["type"] == "tool"]
    assert len(tool_events) == 1 and tool_events[0]["name"] == "observe"
    run = json.loads((Path(res["report"]).parent / "run.json").read_text())
    assert any(e["op"] == "ai" and e["verdict"] == "FAIL" and "budget" in (e["detail"] or "") for e in run["entries"])


def test_agent_token_usage_without_usage_field_is_estimated(env):
    state = env["state"]
    llm = FakeLlm([
        {"role": "assistant", "content": "", "tool_calls": [call("observe", {})]},
        {"role": "assistant", "content": "好了"},
    ])
    res = run_agent(state, "fake-1", "观察一下", llm)
    assert res["ok"] is True and res["tokens_used"] > 0
