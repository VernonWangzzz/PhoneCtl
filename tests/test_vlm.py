from __future__ import annotations

import pytest

from phonectl.models import Observation
from phonectl.perceive.vlm import VlmBudgetExceeded, VlmPerceiver


def test_disabled_returns_none():
    calls = []
    p = VlmPerceiver(enabled=False, ask=lambda shot, target: calls.append(1) or {})
    assert p.find(Observation(device_id="d"), b"png", "x") is None
    assert calls == []


def test_found_bbox_normalized():
    p = VlmPerceiver(enabled=True, ask=lambda shot, target: {
        "found": True, "bbox": {"x": 0.2, "y": 0.3, "w": 0.2, "h": 0.1}, "confidence": 0.9})
    r = p.find(Observation(device_id="d"), b"png", "Add To Cart")
    assert r is not None and r.source == "vlm"
    assert r.bbox.cx == pytest.approx(0.3)
    assert r.confidence == 0.9


def test_not_found_and_invalid_bbox():
    p = VlmPerceiver(enabled=True, ask=lambda s, t: {"found": False})
    assert p.find(Observation(device_id="d"), b"png", "x") is None
    p2 = VlmPerceiver(enabled=True, ask=lambda s, t: {"found": True, "bbox": {"x": 0.5, "y": 0.5, "w": 0, "h": 0}})
    assert p2.find(Observation(device_id="d"), b"png", "x") is None


def test_budget_exceeded():
    p = VlmPerceiver(enabled=True, max_calls=1, ask=lambda s, t: {"found": True, "bbox": {"x": 0, "y": 0, "w": 0.1, "h": 0.1}})
    assert p.find(Observation(device_id="d"), b"png", "x") is not None
    with pytest.raises(VlmBudgetExceeded):
        p.find(Observation(device_id="d"), b"png", "x")


def test_parse_json_tolerates_fences_and_prose():
    from phonectl.perceive.vlm import VlmPerceiver

    fenced = '```json\n{"found": true, "bbox": {"x": 0.1, "y": 0.2, "w": 0.3, "h": 0.05}, "confidence": 0.9}\n```'
    data = VlmPerceiver._parse_json(fenced)
    assert data["found"] is True and data["bbox"]["w"] == 0.3
    prose = '定位结果如下：{"found": true, "bbox": [0.1, 0.2, 0.3, 0.05], "confidence": 0.8} 完毕'
    data = VlmPerceiver._parse_json(prose)
    assert data["bbox"] == [0.1, 0.2, 0.3, 0.05]
    assert VlmPerceiver._parse_json("not json") == {}


def test_bbox_parts_variants():
    from phonectl.perceive.vlm import VlmPerceiver

    assert VlmPerceiver._bbox_parts({"x": "0.1", "y": 0.2, "w": 0.3, "h": 0.4})["h"] == 0.4
    # 键名错但按顺序四个数（GLM 实测偶发 {"x":0.1,"y":0.2,"0.3","0.4"} 类输出）
    assert VlmPerceiver._bbox_parts({"a": 0.1, "b": 0.2, "c": 0.3, "d": 0.4})["w"] == 0.3
    assert VlmPerceiver._bbox_parts([0.1, 0.2, 0.3, 0.4])["y"] == 0.2
    assert VlmPerceiver._bbox_parts("0.1, 0.2, 0.3, 0.4")["w"] == 0.3
    assert VlmPerceiver._bbox_parts(None) is None
    assert VlmPerceiver._bbox_parts({"x": 1}) is None


def test_glm_malformed_bbox_still_located():
    p = VlmPerceiver(enabled=True, ask=lambda s, t: {
        "found": True, "bbox": {"a": 0.1, "b": 0.2, "c": 0.2, "d": 0.1}, "confidence": 0.9})
    r = p.find(Observation(device_id="d"), b"png", "x")
    assert r is not None and abs(r.bbox.cx - 0.2) < 1e-6 and r.source == "vlm"


def test_factory_appends_vlm_when_enabled(tmp_path):
    from phonectl.config import Config
    from phonectl.perceive.factory import build_chain

    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path, vlm_enabled=True)
    names = build_chain(cfg).names()
    assert names[-1] == "vlm" and "tree" in names
    cfg2 = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path, vlm_enabled=False)
    assert "vlm" not in build_chain(cfg2).names()


def test_vlm_env_overrides(monkeypatch):
    monkeypatch.setenv("PHONECTL_LLM_BASE_URL", "https://api.deepseek.com")
    monkeypatch.setenv("PHONECTL_LLM_API_KEY", "llm-key")
    monkeypatch.setenv("PHONECTL_LLM_MODEL", "deepseek-chat")
    monkeypatch.setenv("PHONECTL_VLM_BASE_URL", "https://open.bigmodel.cn/api/paas/v4")
    monkeypatch.setenv("PHONECTL_VLM_API_KEY", "vlm-key")
    monkeypatch.setenv("PHONECTL_VLM_MODEL", "glm-4.5v")
    monkeypatch.setenv("PHONECTL_VLM_THINKING", "disabled")
    p = VlmPerceiver(enabled=True)
    assert p.base_url.endswith("/v4") and p.model == "glm-4.5v" and p.api_key == "vlm-key"
    assert p.thinking == "disabled"
