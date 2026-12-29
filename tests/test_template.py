from __future__ import annotations

import io

import numpy as np
from PIL import Image, ImageDraw

from phonectl.models import Observation
from phonectl.perceive.template import TemplatePerceiver


def make_screen_and_template(tmp_path, w=402, h=874, box=(150, 500, 100, 60)):
    img = Image.new("RGB", (w, h), (230, 230, 230))
    draw = ImageDraw.Draw(img)
    x, y, bw, bh = box
    draw.rectangle([x, y, x + bw, y + bh], fill=(20, 20, 20))
    draw.rectangle([x + 10, y + 10, x + bw - 10, y + bh - 10], fill=(240, 240, 240))
    draw.rectangle([x + 20, y + 20, x + bw - 20, y + bh - 20], fill=(200, 30, 30))
    shot_buf = io.BytesIO()
    img.save(shot_buf, format="PNG")
    tpl = img.crop((x, y, x + bw, y + bh))
    tpl_path = tmp_path / "btn.png"
    tpl.save(tpl_path)
    return shot_buf.getvalue(), tpl_path


def test_template_finds_region(tmp_path):
    shot, tpl_path = make_screen_and_template(tmp_path)
    obs = Observation(device_id="d", width=402, height=874)
    p = TemplatePerceiver(tmp_path, threshold=0.6)
    r = p.find(obs, shot, "btn.png")
    assert r is not None and r.source == "template"
    assert r.confidence > 0.9
    # 中心应在 (200/402, 530/874) ≈ (0.498, 0.606)
    assert abs(r.bbox.cx - 0.498) < 0.03
    assert abs(r.bbox.cy - 0.606) < 0.03


def test_template_missing_or_low_score(tmp_path):
    shot, _ = make_screen_and_template(tmp_path)
    obs = Observation(device_id="d", width=402, height=874)
    p = TemplatePerceiver(tmp_path)
    assert p.find(obs, shot, "nope.png") is None
    # 任意噪声模板（与画面完全无关）→ 低于阈值
    tpl = tmp_path / "noise.png"
    arr = (np.random.default_rng(0).random((30, 30, 3)) * 255).astype("uint8")
    Image.fromarray(arr).save(tpl)
    assert p.find(obs, shot, "noise.png") is None
