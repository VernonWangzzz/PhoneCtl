from __future__ import annotations

import base64
import sys
from pathlib import Path

import httpx
import pytest

from phonectl.config import Config
from phonectl.models import Observation
from phonectl.perceive.factory import build_chain
from phonectl.perceive.ocr_remote import RemoteOcrPerceiver


class FakeResp:
    def __init__(self, data):
        self._data = data

    def raise_for_status(self):
        return None

    def json(self):
        return self._data


def test_remote_ocr_perceiver_normalizes_bbox_and_scores(monkeypatch):
    calls = []

    def fake_post(url, json=None, timeout=None):
        calls.append((url, json, timeout))
        return FakeResp({
            "ok": True, "engine": "rapidocr-test", "width": 1000, "height": 500,
            "blocks": [
                {"text": "设置", "confidence": 0.9, "bbox": {"x": 100, "y": 200, "w": 50, "h": 20}},
                {"text": "蓝牙已开启", "confidence": 0.8, "bbox": {"x": 300, "y": 100, "w": 100, "h": 40}},
            ],
        })

    monkeypatch.setattr(httpx, "post", fake_post)
    p = RemoteOcrPerceiver("http://vision.local:8850/", timeout=5)
    assert p.enabled is True
    obs = Observation(device_id="d", width=1000, height=500, nodes=[])
    shot = b"\x89PNGfake"
    r = p.find(obs, shot, "蓝牙")
    assert r is not None and r.source == "ocr"
    assert r.text == "蓝牙已开启"
    assert r.bbox.x == pytest.approx(0.3) and r.bbox.y == pytest.approx(0.2)
    assert r.bbox.w == pytest.approx(0.1) and r.bbox.h == pytest.approx(0.08)
    assert r.confidence > 0.7
    assert r.raw["remote"] is True and r.raw["engine"] == "rapidocr-test"
    url, body, timeout = calls[0]
    assert url == "http://vision.local:8850/vision/ocr"
    assert base64.b64decode(body["image_b64"]) == shot and timeout == 5
    # 不匹配返回 None
    assert p.find(obs, shot, "完全不存在的文字XYZ") is None
    # 无截图返回 None 且不发请求
    n = len(calls)
    assert p.find(obs, None, "设置") is None and len(calls) == n


@pytest.mark.skipif(sys.platform != "darwin", reason="无 vision_url 时回退 macOS Vision OCR")
def test_factory_uses_remote_ocr_when_vision_url_configured(tmp_path: Path):
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path,
                 vision_url="http://127.0.0.1:8850", perceive=["ocr"])
    chain = build_chain(cfg)
    assert len(chain.perceivers) == 1
    assert isinstance(chain.perceivers[0], RemoteOcrPerceiver)
    cfg2 = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path, perceive=["ocr"])
    chain2 = build_chain(cfg2)
    assert chain2.perceivers and not isinstance(chain2.perceivers[0], RemoteOcrPerceiver)
