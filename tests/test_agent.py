from __future__ import annotations

from typing import Any

import pytest

from phonectl.ai.agent import TOOL_SCHEMAS, run_agent
from phonectl.ai.llm import LlmConfig
from phonectl.config import Config
from phonectl.devices.pool import DevicePool
from phonectl.perceive.chain import PerceiveChain
from phonectl.perceive.tree import TreePerceiver
from phonectl.service import AppState
from tests.conftest import FakeDriver


class FakeLlm:
    """脚本化 LLM：按顺序返回 assistant message。"""

    def __init__(self, replies: list[dict[str, Any]]):
        self.replies = list(replies)
        self.calls: list[list[dict[str, Any]]] = []

    def chat_completion(self, messages, tools=None, temperature=0.0):
        assert tools and any(t["function"]["name"] == "observe" for t in tools)
        self.calls.append(list(messages))
        return self.replies.pop(0) if self.replies else {"role": "assistant", "content": "完成"}


def call(name: str, args: dict[str, Any], cid: str = "c1") -> dict[str, Any]:
    import json

    return {"id": cid, "type": "function",
            "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}


@pytest.fixture
def env(tmp_path):
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path)
    cfg.ensure_dirs()
    drv = FakeDriver()
    state = AppState(cfg, pool=DevicePool([drv]), chain=PerceiveChain([TreePerceiver()]))
    state.refresh_devices()
    return {"state": state, "driver": drv, "cfg": cfg, "tmp": tmp_path}


def test_agent_tap_text_then_answer(env):
    llm = FakeLlm([
        {"role": "assistant", "content": "", "tool_calls": [call("tap_text", {"target": "Menu"})]},
        {"role": "assistant", "content": "已经点开 Menu。"},
    ])
    events: list[dict[str, Any]] = []
    res = run_agent(env["state"], "fake-1", "点开 Menu", llm, on_event=events.append)
    assert res["ok"] is True and res["answer"] == "已经点开 Menu。"
    assert res["steps"] == 2
    assert len(env["driver"].taps) == 1
    x, y, norm = env["driver"].taps[0]
    assert 0 < x < 1 and 0 < y < 1
    # 工具结果回填给模型
    tool_msgs = [m for m in llm.calls[1] if m.get("role") == "tool"]
    assert tool_msgs and "Menu" in tool_msgs[0]["content"]
    # 证据落盘
    from pathlib import Path
    rep = Path(res["report"])
    assert rep.exists() and "ai-agent" in rep.read_text()
    types = [e["type"] for e in events]
    assert types == ["tool", "answer"]


def test_agent_locate_failure_is_reported_not_tapped(env):
    llm = FakeLlm([
        {"role": "assistant", "content": "", "tool_calls": [call("tap_text", {"target": "不存在的按钮"})]},
        {"role": "assistant", "content": "找不到，已停下。"},
    ])
    res = run_agent(env["state"], "fake-1", "点不存在的按钮", llm)
    assert res["ok"] is True
    assert env["driver"].taps == []  # 定位失败绝不盲点
    tool_msgs = [m for m in llm.calls[1] if m.get("role") == "tool"]
    assert "error" in tool_msgs[0]["content"]
    from phonectl.evidence.session import load_run

    run = load_run(res["report"].replace("report.md", "run.json"))
    assert any(e["verdict"] == "FAIL" for e in run["entries"])
    assert any(e.get("screenshot") for e in run["entries"])  # 失败步骤有截图证据


def test_agent_ask_human_stops(env):
    llm = FakeLlm([
        {"role": "assistant", "content": "需要验证码", "tool_calls": [call("ask_human", {"reason": "需要输入验证码"})]},
        {"role": "assistant", "content": "不应该走到这里"},
    ])
    res = run_agent(env["state"], "fake-1", "登录", llm)
    assert res["ok"] is False and "need_human" in (res["reason"] or "")
    assert "验证码" in res["reason"]
    assert res["answer"] == ""


def test_agent_max_steps(env):
    reply = {"role": "assistant", "content": "", "tool_calls": [call("observe", {})]}
    llm = FakeLlm([reply] * 10)
    res = run_agent(env["state"], "fake-1", "永远观察", llm, max_steps=3)
    assert res["ok"] is False and "max_steps" in (res["reason"] or "")
    assert res["steps"] == 3


def test_agent_unknown_tool_fed_back(env):
    llm = FakeLlm([
        {"role": "assistant", "content": "", "tool_calls": [call("rm_rf", {"path": "/"})]},
        {"role": "assistant", "content": "改好了"},
    ])
    res = run_agent(env["state"], "fake-1", "x", llm)
    assert res["ok"] is True
    tool_msgs = [m for m in llm.calls[1] if m.get("role") == "tool"]
    assert "unknown_tool" in tool_msgs[0]["content"]


def test_agent_tap_xy_type_swipe_press(env):
    llm = FakeLlm([
        {"role": "assistant", "content": "", "tool_calls": [
            call("tap_xy", {"x": 0.25, "y": 0.5}, "a"),
            call("type_text", {"text": "hello"}, "b"),
            call("swipe", {"x1": 0.5, "y1": 0.8, "x2": 0.5, "y2": 0.2}, "c"),
            call("press", {"key": "back"}, "d"),
            call("find", {"target": "Pickup 8"}, "e"),
            call("wait_text", {"text": "Pickup", "timeout": 0.5}, "f"),
        ]},
        {"role": "assistant", "content": "ok"},
    ])
    res = run_agent(env["state"], "fake-1", "x", llm)
    assert res["ok"] is True
    assert env["driver"].taps == [(0.25, 0.5, True)]
    assert env["driver"].typed == ["hello"]
    assert env["driver"].swipes and env["driver"].swipes[0][5] is True
    assert env["driver"].pressed == ["back"]
    msgs = [m for m in llm.calls[1] if m.get("role") == "tool"]
    import json as _json

    find_res = _json.loads(msgs[4]["content"])
    assert find_res["source"] == "tree" and "bbox" in find_res
    wait_res = _json.loads(msgs[5]["content"])
    assert wait_res["found"] is True


def test_llm_config_deepseek_fallback(monkeypatch):
    for k in ("PHONECTL_LLM_BASE_URL", "PHONECTL_LLM_API_KEY", "PHONECTL_LLM_MODEL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    with pytest.raises(Exception):
        LlmConfig.from_env()
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
    cfg = LlmConfig.from_env()
    assert cfg.base_url == "https://api.deepseek.com"
    assert cfg.model == "deepseek-chat" and cfg.api_key == "sk-test"
    # PHONECTL_LLM_* 优先
    monkeypatch.setenv("PHONECTL_LLM_BASE_URL", "https://bigmodel.cn/api/paas/v4")
    monkeypatch.setenv("PHONECTL_LLM_API_KEY", "k2")
    monkeypatch.setenv("PHONECTL_LLM_MODEL", "glm-4")
    cfg = LlmConfig.from_env()
    assert cfg.model == "glm-4" and cfg.base_url.endswith("/v4")


def test_observe_keeps_values_names_centers_and_late_fields(env):
    """回归：observe 必须保留 TextField value/name/center，且不能因前 60 节点截断丢掉输入框。"""
    from phonectl.ai.agent import execute_tool
    from phonectl.models import Observation

    nodes = [{"type": "Other", "label": "垂直滚动条, 1页", "rect": [0, 0, 10, 10]}]
    nodes += [{"type": "Button", "label": "q", "rect": [0, 0, 10, 10]} for _ in range(70)]
    nodes += [
        {"type": "TextField", "label": "收件人：", "name": "To:", "value": "13800138000",
         "rect": [30, 142, 347, 48]},
        {"type": "TextField", "label": "信息", "name": "messageBodyField", "rect": [79, 488, 263, 41]},
        {"type": "Button", "label": "换行", "name": "Return", "rect": [300, 759, 100, 54]},
    ]
    env["driver"].nodes = nodes
    res = execute_tool(env["state"], "fake-1", "observe", {})
    by_name = {n.get("name"): n for n in res["nodes"] if n.get("name")}
    assert by_name["To:"]["value"] == "13800138000"
    assert by_name["To:"]["label"] == "收件人："
    assert by_name["To:"]["center"] == [round((30 + 347 / 2) / 402, 4), round((142 + 48 / 2) / 874, 4)]
    assert by_name["messageBodyField"]["center"] == [round((79 + 263 / 2) / 402, 4),
                                                     round((488 + 41 / 2) / 874, 4)]
    assert by_name["Return"]["center"][1] > 0.8
    # 无意义的滚动条/单字符键盘键被过滤
    assert not any("滚动条" in str(n.get("label") or "") for n in res["nodes"])
    assert not any(n.get("type") == "Button" and str(n.get("label") or "") == "q" for n in res["nodes"])


def test_agent_type_text_submit_passes_through(env):
    llm = FakeLlm([
        {"role": "assistant", "content": "", "tool_calls": [
            call("type_text", {"text": "13800138000", "submit": True})]},
        {"role": "assistant", "content": "done"},
    ])
    res = run_agent(env["state"], "fake-1", "确认收件人", llm)
    assert res["ok"] is True
    assert env["driver"].typed == ["13800138000"]
    assert getattr(env["driver"], "typed_submit", []) == ["13800138000"]


def test_agent_detects_repeating_tool_cycle(env):
    seq = [
        {"role": "assistant", "content": "", "tool_calls": [call("tap_xy", {"x": 0.3, "y": 0.19})]},
        {"role": "assistant", "content": "", "tool_calls": [call("type_text", {"text": "13800138000"})]},
    ] * 4
    llm = FakeLlm(seq)
    res = run_agent(env["state"], "fake-1", "循环", llm, max_steps=10)
    assert res["ok"] is False
    assert "stuck_repeating" in (res["reason"] or "")
    assert res["steps"] < 10


def test_agent_launch_app_tool(env):
    llm = FakeLlm([
        {"role": "assistant", "content": "", "tool_calls": [call("launch_app", {"bundle_id": "com.apple.Maps"})]},
        {"role": "assistant", "content": "已打开地图"},
    ])
    res = run_agent(env["state"], "fake-1", "打开地图", llm)
    assert res["ok"] is True
    assert env["driver"].launched == ["com.apple.Maps"]
