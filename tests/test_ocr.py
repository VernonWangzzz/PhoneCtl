from __future__ import annotations

import io

import pytest
from PIL import Image, ImageDraw, ImageFont

from phonectl.models import Observation
from phonectl.perceive.ocr import OcrPerceiver, _HAS_VISION, recognize

pytestmark = pytest.mark.skipif(not _HAS_VISION, reason="macOS Vision only")


def _vision_call(fn, *args, **kwargs):
    """调用 Vision；若命中系统级 E5RT 资源错误（高负载/内存紧张时 Apple 框架返回）则 skip 而不是误报回归。"""
    try:
        return fn(*args, **kwargs)
    except RuntimeError as exc:
        if "Vision OCR failed" in str(exc) or "e5rt" in str(exc).lower():
            pytest.skip(f"macOS Vision 当前不可用（E5RT 资源/系统负载）：{str(exc)[:120]}")
        raise


def screen_with_text(tmp_path, w=402, h=874, text="Add To Cart", xy=(80, 700), size=30):
    img = Image.new("RGB", (w, h), "white")
    draw = ImageDraw.Draw(img)
    font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", size)
    draw.text(xy, text, fill="black", font=font)
    p = tmp_path / "screen.png"
    img.save(p, format="PNG")
    return p.read_bytes()


def test_recognize_returns_text_bbox(tmp_path):
    png = screen_with_text(tmp_path)
    items = _vision_call(recognize, png)
    assert items, "Vision 应识别出文字"
    texts = " ".join(i["text"] for i in items)
    assert "Add" in texts and "Cart" in texts
    item = max(items, key=lambda i: i["confidence"])
    assert 0 <= item["bbox"].x <= 1 and 0 <= item["bbox"].y <= 1


def test_recognize_retries_once_on_transient_vision_failure(monkeypatch):
    import phonectl.perceive.ocr as ocr_mod

    class FakeReq:
        def results(self):
            return []

    calls = {"n": 0}

    def flaky(image, languages, lvl):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("Vision OCR failed: transient")
        return FakeReq()

    monkeypatch.setattr(ocr_mod, "_cgimage", lambda b: object())
    monkeypatch.setattr(ocr_mod, "_recognize_once", flaky)
    assert ocr_mod.recognize(b"fake") == [] and calls["n"] == 2

    calls["n"] = 0
    monkeypatch.setattr(ocr_mod, "_recognize_once", lambda *a: (_ for _ in ()).throw(RuntimeError("always")))
    with pytest.raises(RuntimeError):
        ocr_mod.recognize(b"fake")


def test_ocr_perceiver_finds_target(tmp_path):
    png = screen_with_text(tmp_path)
    obs = Observation(device_id="d", width=402, height=874)
    p = OcrPerceiver()
    r = _vision_call(p.find, obs, png, "Add To Cart")
    assert r is not None and r.source == "ocr"
    # 文字画在 y=700 附近（30px 高）→ 归一化 y 约 0.80±0.06
    assert 0.72 < r.bbox.cy < 0.90
    assert 0.0 < r.bbox.cx < 0.9


def test_ocr_perceiver_miss(tmp_path):
    png = screen_with_text(tmp_path)
    obs = Observation(device_id="d", width=402, height=874)
    assert _vision_call(OcrPerceiver().find, obs, png, "完全不存在的文案") is None
