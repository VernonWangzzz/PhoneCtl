"""tests/test_image_ops.py — 主机侧找色/多点找色/模板匹配。"""
from __future__ import annotations

import base64
import io

import numpy as np
import pytest
from PIL import Image, ImageDraw

from phonectl import image_ops as ops


def _png(w=64, h=48) -> bytes:
    img = Image.new("RGB", (w, h), (255, 0, 0))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_find_color_basic_tolerance_roi():
    png = _png()
    r = ops.find_color(png, "#FF0000", 12)
    assert r["found"] is True and r["x"] == 0 and r["y"] == 0
    assert r["width"] == 64 and r["height"] == 48
    assert r["nx"] == 0.0 and r["ny"] == 0.0 and r["color"] == "#FF0000"
    # 容差外/无此色 → found false
    assert ops.find_color(png, "#00FF00", 12)["found"] is False
    assert ops.find_color(png, "#C80000", 1)["found"] is False
    assert ops.find_color(png, "#C80000", 60)["found"] is True
    # ROI [x,y,w,h] 内无命中（红色全图，改找蓝色在 ROI 内）
    img = Image.new("RGB", (64, 48), (255, 0, 0))
    ImageDraw.Draw(img).rectangle([20, 10, 30, 20], fill=(0, 0, 255))
    buf = io.BytesIO(); img.save(buf, format="PNG")
    png2 = buf.getvalue()
    hit = ops.find_color(png2, "#0000FF", 10)
    assert hit["found"] and hit["x"] == 20 and hit["y"] == 10
    assert ops.find_color(png2, "#0000FF", 10, [0, 0, 10, 10])["found"] is False
    assert ops.find_color(png2, "#0000FF", 10, {"x": 15, "y": 5, "w": 30, "h": 30})["found"] is True
    with pytest.raises(ValueError):
        ops.find_color(png, "red", 10)


def test_find_multi_color_and_errors():
    img = Image.new("RGB", (40, 40), (0, 0, 0))
    d = ImageDraw.Draw(img)
    d.point((10, 10), fill=(255, 0, 0))
    d.point((12, 10), fill=(0, 255, 0))
    buf = io.BytesIO(); img.save(buf, format="PNG")
    png = buf.getvalue()
    pts = [{"color": "#FF0000", "dx": 0, "dy": 0}, {"color": "#00FF00", "dx": 2, "dy": 0}]
    r = ops.find_multi_color(png, pts, 5)
    assert r["found"] is True and r["x"] == 10 and r["y"] == 10 and r["points"] == 2
    assert ops.find_multi_color(png, [{"color": "#FF0000"}, {"color": "#0000FF", "dx": 2}], 5)["found"] is False
    with pytest.raises(ValueError):
        ops.find_multi_color(png, [], 5)


def test_find_template_and_threshold_roi():
    img = Image.new("RGB", (80, 60), (30, 30, 30))
    d = ImageDraw.Draw(img)
    d.rectangle([30, 20, 49, 39], fill=(255, 255, 255))
    d.line([32, 22, 47, 37], fill=(0, 0, 0), width=2)
    d.line([32, 37, 47, 22], fill=(0, 0, 0), width=2)
    buf = io.BytesIO(); img.save(buf, format="PNG")
    png = buf.getvalue()
    tpl_img = img.crop((30, 20, 50, 40))
    tbuf = io.BytesIO(); tpl_img.save(tbuf, format="PNG")
    tpl_b64 = base64.b64encode(tbuf.getvalue()).decode()
    r = ops.find_template(png, tpl_b64, 0.9)
    assert r["found"] is True and r["x"] == 30 and r["y"] == 20 and r["w"] == 20 and r["h"] == 20
    assert abs(r["nx"] - (40 / 80)) < 1e-4 and abs(r["ny"] - (30 / 60)) < 1e-4
    # data URL 与高阈值/ROI
    r2 = ops.find_template(png, "data:image/png;base64," + tpl_b64, 0.99, [0, 0, 80, 60])
    assert r2["found"] is True
    assert ops.find_template(png, tpl_b64, 0.9, [0, 0, 20, 20])["found"] is False
    # 纯色模板拒绝
    flat = Image.new("RGB", (10, 10), (255, 255, 255))
    fb = io.BytesIO(); flat.save(fb, format="PNG")
    with pytest.raises(ValueError):
        ops.find_template(png, base64.b64encode(fb.getvalue()).decode(), 0.8)
