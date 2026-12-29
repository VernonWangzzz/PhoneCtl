from __future__ import annotations

import base64
import io
import os

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFont, ImageFilter

from services.vision.app import create_app


def b64_img(img: Image.Image) -> str:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode()


def decode_b64(s: str) -> Image.Image:
    return Image.open(io.BytesIO(base64.b64decode(s)))


class FakeOCR:
    name = "fake-ocr"

    def available(self):
        return True

    def recognize(self, image_bytes, *, lang="ch", roi=None):
        assert image_bytes.startswith(b"\x89PNG")
        x, y = (roi[0], roi[1]) if roi else (0, 0)
        return [{"text": "通用", "box": [[1 + x, 2 + y], [9 + x, 2 + y], [9 + x, 8 + y], [1 + x, 8 + y]],
                 "confidence": 0.93}]


class DownOCR(FakeOCR):
    def available(self):
        return False


def test_health_and_fake_ocr_roi_offset():
    c = TestClient(create_app(FakeOCR()))
    h = c.get("/health").json()
    assert h["ok"] and h["ocr"] == {"engine": "fake-ocr", "available": True}
    assert h["find_image"] is True and h["find_color"] is True
    r = c.post("/vision/ocr", json={"image_b64": b64_img(Image.new("RGB", (20, 20))), "roi": [10, 20, 30, 40]})
    assert r.status_code == 200
    b = r.json()["blocks"][0]
    assert b["text"] == "通用" and b["confidence"] == 0.93
    assert b["bbox"] == {"x": 11.0, "y": 22.0, "w": 8.0, "h": 6.0}
    assert c.post("/vision/ocr", json={"image_b64": "!!!"}).status_code == 400
    assert c.post("/vision/ocr", json={}).status_code == 422
    down = TestClient(create_app(DownOCR()))
    assert down.get("/health").json()["ocr"]["available"] is False
    assert down.post("/vision/ocr", json={"image_b64": b64_img(Image.new("RGB", (8, 8)))}).status_code == 503


def test_find_image_multiscale_roi_and_texture_guard():
    img = Image.new("RGB", (400, 300), "white")
    d = ImageDraw.Draw(img)
    for i in range(0, 400, 20):
        d.line((i, 0, i, 300), fill=(30, 60, 90))
    for j in range(0, 300, 17):
        d.line((0, j, 400, j), fill=(200, 120, 40))
    d.rectangle((150, 100, 250, 170), fill=(20, 160, 90))
    d.polygon([(170, 120), (230, 125), (200, 160)], fill=(240, 240, 60))
    # 右上角画唯一棋盘格，避免在左侧 ROI 中误匹配
    for yy in range(30, 71, 5):
        for xx in range(330, 381, 5):
            col = (200, 40, 40) if ((xx // 5 + yy // 5) % 2 == 0) else (20, 20, 200)
            d.rectangle((xx, yy, xx + 4, yy + 4), fill=col)
    tpl = img.crop((150, 100, 251, 171))
    c = TestClient(create_app(FakeOCR()))
    r = c.post("/vision/find_image", json={"image_b64": b64_img(img), "template_b64": b64_img(tpl)})
    assert r.status_code == 200
    j = r.json()
    assert j["found"] is True and j["score"] > 0.95 and j["scale"] == 1.0
    assert abs(j["x"] - 150) <= 1 and abs(j["y"] - 100) <= 1
    assert abs(j["nx"] - (200 / 400)) < 0.02 and abs(j["ny"] - (135 / 300)) < 0.02
    assert "took_ms" in j
    # 缩放 0.9 的模板仍应命中
    tpl_small = tpl.resize((91, 64))
    r2 = c.post("/vision/find_image", json={"image_b64": b64_img(img), "template_b64": b64_img(tpl_small),
                                            "threshold": 0.6}).json()
    assert r2["found"] is True and r2["scale"] in (0.9, 1.0, 1.1)
    # ROI 外的好模板（右上红块）在左侧 ROI 内找不到
    red = img.crop((330, 30, 381, 71))
    r3 = c.post("/vision/find_image", json={"image_b64": b64_img(img), "template_b64": b64_img(red),
                                            "roi": [0, 0, 200, 300], "threshold": 0.9}).json()
    assert r3["found"] is False
    # 纯色模板拒绝
    solid = Image.new("RGB", (40, 30), (22, 197, 94))
    r4 = c.post("/vision/find_image", json={"image_b64": b64_img(img), "template_b64": b64_img(solid)})
    assert r4.status_code == 400 and "纹理" in r4.text
    # 非法 base64
    assert c.post("/vision/find_image", json={"image_b64": "!!", "template_b64": b64_img(tpl)}).status_code == 400


def test_find_color_single_multi_roi_and_miss():
    img = Image.new("RGB", (300, 200), "white")
    d = ImageDraw.Draw(img)
    d.rectangle((120, 80, 160, 110), fill=(0x22, 0xC5, 0x5E))
    d.point((100, 100), fill=(0xFF, 0x00, 0x00))
    d.point((108, 104), fill=(0x00, 0xFF, 0x00))
    c = TestClient(create_app(FakeOCR()))
    r = c.post("/vision/find_color", json={"image_b64": b64_img(img), "color": "#22C55E", "tolerance": 2}).json()
    assert r["found"] is True and (r["x"], r["y"]) == (120, 80)
    assert r["color"] == "#22C55E" and abs(r["nx"] - 120.5 / 300) < 0.001
    # ROI 跳过绿色矩形
    r2 = c.post("/vision/find_color", json={"image_b64": b64_img(img), "color": "#22C55E",
                                            "tolerance": 2, "roi": [200, 0, 100, 200]}).json()
    assert r2["found"] is False
    # 多点找色：红锚点 + (8,4) 处绿色
    r3 = c.post("/vision/find_color", json={"image_b64": b64_img(img), "tolerance": 0,
                                            "colors": [{"dx": 0, "dy": 0, "color": "#FF0000"},
                                                       {"dx": 8, "dy": 4, "color": "#00FF00"}]}).json()
    assert r3["found"] is True and (r3["x"], r3["y"]) == (100, 100) and r3["points"] == 2
    # 多点不匹配
    r4 = c.post("/vision/find_color", json={"image_b64": b64_img(img), "tolerance": 0,
                                            "colors": [{"dx": 0, "dy": 0, "color": "#FF0000"},
                                                       {"dx": 5, "dy": 5, "color": "#0000FF"}]}).json()
    assert r4["found"] is False


def test_rapidocr_real_ocr_on_generated_image():
    pytest.importorskip("rapidocr")
    img = Image.new("RGB", (900, 260), "white")
    d = ImageDraw.Draw(img)
    font = None
    for p in ("/System/Library/Fonts/STHeiti Medium.ttc", "/System/Library/Fonts/Supplemental/Arial Unicode.ttf"):
        if os.path.exists(p):
            try:
                font = ImageFont.truetype(p, 44)
                break
            except Exception:
                pass
    if font is None:
        font = ImageFont.load_default(size=44)
    d.text((30, 30), "设置 蓝牙 NFC 无线局域网", fill="black", font=font)
    d.text((30, 130), "Settings OK 42", fill="black", font=font)
    c = TestClient(create_app())
    h = c.get("/health").json()
    assert h["ocr"]["available"] is True
    r = c.post("/vision/ocr", json={"image_b64": b64_img(img)})
    assert r.status_code == 200, r.text
    j = r.json()
    texts = [b["text"] for b in j["blocks"]]
    assert any("蓝牙" in t or "NFC" in t for t in texts), texts
    assert any("Settings" in t or "42" in t for t in texts), texts
    assert j["count"] == len(texts) and j["took_ms"] >= 0
    # ROI 坐标偏移：只识别下半部分，box.y 应在 130 附近
    r2 = c.post("/vision/ocr", json={"image_b64": b64_img(img), "roi": [0, 110, 900, 150]}).json()
    assert any("Settings" in b["text"] for b in r2["blocks"]), r2["blocks"]
    for b in r2["blocks"]:
        assert b["bbox"]["y"] >= 100


def test_detect_fail_closed():
    c = TestClient(create_app(FakeOCR()))
    r = c.post("/vision/detect", json={"image_b64": b64_img(Image.new("RGB", (8, 8)))})
    assert r.status_code == 503 and "模型" in r.text
