from __future__ import annotations

import importlib.util
import io
import json
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("ocr_bench", ROOT / "tools" / "ocr-bench" / "bench.py")
assert _spec and _spec.loader
bench = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bench)


def test_ocr_bench_metrics():
    assert bench.normalize(" Pickup  8 ") == "pickup8"
    assert bench.cer("ab cd", "ab cd") == 0.0
    assert bench.cer("abcd", "abxd") == 0.25
    assert bench.cer("", "") == 0.0 and bench.cer("", "x") == 1.0
    hit, total, rec = bench.line_recall(["Pickup 8", "提交订单"], "pickup8 提交 订单")
    assert hit == 2 and total == 2 and rec == 1.0
    hit2, total2, _ = bench.line_recall(["A", "B"], "A only")
    assert hit2 == 1 and total2 == 2
    assert bench.percentile([10, 20, 30, 40], 0.5) == 30.0 or bench.percentile([10, 20, 30, 40], 0.5) == 20.0
    assert bench.percentile([], 0.9) == 0.0
    rep = {"generated_at": "now", "dataset": {"images": 3, "width": 1080, "height": 2340, "lines": 14},
           "slo_ms": 300.0, "slo_recall": 0.9, "slo_cer": 0.05, "any_slo_ok": True, "engines": [
               {"engine": "e1", "available": True, "cold_ms": 200.0, "p50_ms": 100.0, "p95_ms": 150.0,
                "line_hit": 13, "line_total": 14, "line_recall": 0.93, "chinese_recall": 1.0,
                "english_recall": 0.8, "cer": 0.0105, "slo_ok": True},
               {"engine": "e2", "available": False, "error": "boom"},
           ]}
    md = bench.render_md(rep)
    assert "OCR 基准报告" in md and "e1" in md and "❌" in md and "NO" not in md.split("任何引擎达标")[1]


def test_ocr_dataset_and_resize_scaling():
    ds = bench.generate_dataset()
    assert len(ds) == 3 and sum(len(x["lines"]) for x in ds) == 14
    png = ds[0]["png"]
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    with Image.open(io.BytesIO(png)) as im:
        assert im.size == (1080, 2340)

    from services.vision.ocr_onnx.app import RapidOCRBackend, _prepare_image

    b = RapidOCRBackend(max_side=1400)
    assert b.max_side == 1400
    assert RapidOCRBackend(max_side=0).max_side == 0
    arr, scale = _prepare_image(png, None, max_side=1400)
    assert arr.shape[0] == 1400 and abs(scale - 1400 / 2340) < 1e-9
    arr0, scale0 = _prepare_image(png, None, max_side=0)
    assert arr0.shape[0] == 2340 and scale0 == 1.0
    # ROI 裁剪 + 缩放
    arr_r, scale_r = _prepare_image(png, [100, 200, 300, 400], max_side=200)
    assert arr_r.shape[0] == 200 and scale_r == 0.5
    assert RapidOCRBackend(max_side=1400)._engine_kind() in ("rapidocr", "rapidocr_onnxruntime", None)


def test_rapidocr_backend_scales_boxes_with_fake_engine():
    from services.vision.ocr_onnx.app import RapidOCRBackend

    import numpy as np

    class FakeEngine:
        def __call__(self, image):
            return SimpleNamespace(txts=("测试",), scores=(0.98,),
                                   boxes=[np.array([[10, 20], [100, 20], [100, 60], [10, 60]], dtype=float)])

    be = RapidOCRBackend(max_side=1400)
    be._engine_kind = lambda: "rapidocr"  # type: ignore[method-assign]
    be._engine = FakeEngine()
    png = bench.generate_dataset()[0]["png"]
    res = be.recognize(png)
    assert res[0]["text"] == "测试" and abs(res[0]["confidence"] - 0.98) < 1e-9
    s = 1400 / 2340
    assert abs(res[0]["box"][0][0] - 10 / s) < 1e-3 and abs(res[0]["box"][0][1] - 20 / s) < 1e-3
    # ROI 偏移 + 不缩放
    be2 = RapidOCRBackend(max_side=0)
    be2._engine_kind = lambda: "rapidocr"  # type: ignore[method-assign]
    be2._engine = FakeEngine()
    res2 = be2.recognize(png, roi=[100, 200, 300, 400])
    assert res2[0]["box"][0] == [110.0, 220.0]


def test_real_dataset_loading_and_best_line_cer(tmp_path):
    from PIL import Image

    img = tmp_path / "a.png"
    Image.new("RGB", (60, 40), "white").save(img)
    (tmp_path / "ground_truth.json").write_text(
        json.dumps({"a.png": ["设置", "Store 88(No.US0001)"]}, ensure_ascii=False), encoding="utf-8")
    ds = bench.load_real_dataset(tmp_path)
    assert len(ds) == 1 and ds[0]["name"] == "a.png" and ds[0]["lines"][0] == "设置"
    assert ds[0]["png"][:8] == b"\x89PNG\r\n\x1a\n"

    # list 形式 + 缺图报错 + 缺清单报错
    (tmp_path / "ground_truth.json").write_text(
        json.dumps([{"file": "a.png", "lines": ["设置"]}], ensure_ascii=False), encoding="utf-8")
    assert bench.load_real_dataset(tmp_path)[0]["lines"] == ["设置"]
    (tmp_path / "ground_truth.json").write_text(json.dumps({"missing.png": ["x"]}), encoding="utf-8")
    try:
        bench.load_real_dataset(tmp_path)
    except FileNotFoundError:
        pass
    else:  # pragma: no cover
        raise AssertionError("缺图应报错")
    (tmp_path / "ground_truth.json").unlink()
    try:
        bench.load_real_dataset(tmp_path)
    except FileNotFoundError:
        pass
    else:  # pragma: no cover
        raise AssertionError("缺 ground_truth.json 应报错")

    # 归一化：全角/标点/连字符差异不计；子串 CER 允许 pred 前后有额外文字
    assert bench.normalize("Store 88（No.US0001）") == bench.normalize("Store 88(No.US0001)")
    assert bench.normalize("12653km away•598") == bench.normalize("12653km away-598")
    assert bench.normalize("12653km away•598 12th Avenue,") == "12653kmaway59812thavenue"
    assert bench.normalize("编辑") == "编辑"
    assert bench.substring_cer("默认应用程序", "默认应用程序 应用程序设置") == 0.0
    assert bench.substring_cer("Store 88(No.US0001)", "Store 88（No.USO0001）") > 0
    assert bench.substring_cer("Last Visited", "Last Visitea Favorite") > 0
    assert bench.best_line_cer(["默认应用程序", "关于手机"], ["默认应用程序 应用程序设置", "关于手机"]) == 0.0


def test_real_mode_run_and_render(monkeypatch):
    fake = lambda png: ["默认应用程序 应用程序设置", "关于手机"]  # noqa: E731
    ds = [{"name": "a.png", "lines": ["默认应用程序", "关于手机"], "png": b"x"}]
    r = bench.run_engine("fake", fake, ds, repeat=2, real=True)
    assert r["line_recall"] == 1.0 and r["cer"] == 0.0 and r["cer_mode"] == "best_line"
    rep = {"generated_at": "now",
           "dataset": {"source": "real", "images": 1, "width": 0, "height": 0, "sizes": "1080x2340", "lines": 2},
           "slo_ms": 300.0, "slo_recall": 0.9, "slo_cer": 0.05, "any_slo_ok": True,
           "engines": [dict(r, slo_ok=True)]}
    md = bench.render_md(rep)
    assert "真实截图" in md and "子串编辑距离" in md and "YES" in md


def test_vision_warmup_and_env_wiring(monkeypatch):
    from phonectl.perceive.ocr import OcrPerceiver, prewarm

    p = OcrPerceiver(level="fast")
    assert p.level == "fast"
    res = prewarm()
    assert isinstance(res, dict) and "ok" in res and "ms" in res

    import services.vision.app as vision_mod

    calls = []

    class FakeBackend:
        name = "fake"

        def available(self):
            return True

        def warmup(self):
            calls.append("warmup")
            return {"ok": True, "ms": 1.0}

        def recognize(self, raw, *, lang="ch", roi=None):
            return []

    monkeypatch.setenv("PHONECTL_VISION_WARMUP", "1")
    app = vision_mod.create_app(ocr_backend=FakeBackend(), detector=SimpleNamespace(available=lambda: False, model_path=""))
    with TestClient(app) as client:
        r = client.get("/health")
        assert r.status_code == 200
    assert calls == ["warmup"] and getattr(app.state, "warmup", None) == {"ok": True, "ms": 1.0}

    # 工厂：PHONECTL_OCR_LEVEL 透传给 OcrPerceiver
    from phonectl.config import Config
    from phonectl.perceive.factory import build_chain

    monkeypatch.setenv("PHONECTL_OCR_LEVEL", "fast")
    monkeypatch.delenv("PHONECTL_OCR_PREWARM", raising=False)
    cfg = Config(data_root=ROOT / "tests" / "_tmp_ocr", templates_dir=ROOT / "tests" / "_tmp_ocr",
                 profiles_dir=ROOT / "tests" / "_tmp_ocr", token="x")
    chain = build_chain(cfg)
    ocr = next((x for x in chain.perceivers if x.name == "ocr"), None)
    if ocr is not None and hasattr(ocr, "level"):
        assert ocr.level == "fast"
