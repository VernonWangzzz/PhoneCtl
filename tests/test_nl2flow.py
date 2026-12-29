from __future__ import annotations

import json

import pytest

from phonectl.ai.llm import LlmClient, LlmConfig, LlmError
from phonectl.ai.nl2flow import NL2FlowError, generate_flow, render_flow_dict
from phonectl.flows.schema import parse_flow


class FakeLlm:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def chat_json(self, system, user):
        self.calls.append(user)
        if not self.replies:
            raise AssertionError("no more replies")
        return self.replies.pop(0)


def test_generate_flow_ok():
    llm = FakeLlm([{"name": "coffee", "variables": {"bundle": "com.x"},
                    "steps": ["launch {{bundle}}", "tap Menu", "wait Pickup 8 5", "observe"]}])
    out = generate_flow("打开菜单等门店出现", llm, name="coffee")
    assert out["attempts"] == 1
    flow = out["flow"]
    assert flow.name == "coffee"
    assert [s.op for s in flow.steps] == ["launch", "tap", "wait", "observe"]
    assert out["dict"]["steps"][0] == "launch {{bundle}}"


def test_generate_flow_retries_once_on_invalid_then_succeeds():
    llm = FakeLlm([
        {"name": "x", "steps": ["teleport home"]},
        {"name": "x", "steps": ["tap Menu"]},
    ])
    out = generate_flow("点菜单", llm, name="x")
    assert out["attempts"] == 2
    assert "上一次输出不合法" in llm.calls[1]


def test_generate_flow_twice_invalid_raises():
    llm = FakeLlm([
        {"name": "x", "steps": ["teleport home"]},
        {"name": "x", "steps": ["tap {{missing}}"]},
    ])
    with pytest.raises(NL2FlowError):
        generate_flow("x", llm, name="x")
    assert len(llm.calls) == 2


def test_generate_flow_wraps_flow_key():
    llm = FakeLlm([{"flow": {"steps": ["observe"]}}])
    out = generate_flow("看看", llm, name="look")
    assert out["flow"].name == "look"


def test_refine_uses_history():
    llm = FakeLlm([{"name": "x", "steps": ["tap Menu", "sleep 3"]}])
    history = [{"op": "tap Menu"}]
    generate_flow("等 3 秒", llm, name="x", history=history)
    assert "已有流程" in llm.calls[0] and "tap Menu" in llm.calls[0]


def test_render_roundtrip_with_dict_steps():
    raw = {"name": "t", "steps": [{"op": "tap Menu", "retry": {"times": 1, "interval": 0},
                                   "on_error": "continue"}], "variables": {"q": "a"}}
    flow = parse_flow(raw)
    rendered = render_flow_dict(flow)
    again = parse_flow(rendered)
    assert again.steps[0].retry and again.steps[0].retry.times == 1
    assert again.steps[0].on_error == "continue"


def test_llm_config_requires_env(monkeypatch):
    for k in ("PHONECTL_LLM_BASE_URL", "PHONECTL_LLM_API_KEY", "PHONECTL_LLM_MODEL"):
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(LlmError):
        LlmConfig.from_env()


def test_llm_client_chat_json_parses(monkeypatch):
    import httpx

    calls = []

    class FakeResp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"choices": [{"message": {"content": json.dumps({"name": "a", "steps": ["observe"]})}}]}

    def fake_post(url, headers=None, json=None, timeout=None):
        calls.append({"url": url, "payload": json})
        return FakeResp()

    monkeypatch.setattr(httpx, "post", fake_post)
    client = LlmClient(LlmConfig("https://api.example.com/v1", "k", "m"))
    data = client.chat_json("sys", "user")
    assert data["name"] == "a"
    assert calls[0]["url"].endswith("/chat/completions")
    assert calls[0]["payload"]["response_format"] == {"type": "json_object"}
