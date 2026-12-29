"""tests/test_yolo_train_pipeline.py — tools/yolo-train/train.py 训练/导出/量化/推理/评估闭环。

依赖可选 extra [train]（torch/onnx/onnxruntime）；未安装时 skip。
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]


def _load_train():
    spec = importlib.util.spec_from_file_location("yolo_train_mod", ROOT / "tools" / "yolo-train" / "train.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_dataset(ds: Path, train_n: int = 6, val_n: int = 2, seed: int = 7) -> None:
    for sub in ("images/train", "images/val", "labels/train", "labels/val"):
        (ds / sub).mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(seed)

    def one(split: str, k: int) -> None:
        S = 64
        img = np.full((S, S, 3), 245, dtype=np.uint8)
        x = int(rng.integers(4, 36))
        y = int(rng.integers(4, 36))
        w = h = 18
        img[y:y + h, x:x + w] = [220, 30, 30]
        Image.fromarray(img).save(ds / f"images/{split}/img{k:02d}.png")
        cx, cy = (x + w / 2) / S, (y + h / 2) / S
        (ds / f"labels/{split}/img{k:02d}.txt").write_text(f"0 {cx:.6f} {cy:.6f} {w / S:.6f} {h / S:.6f}\n",
                                                         encoding="utf-8")

    for k in range(train_n):
        one("train", k)
    for k in range(val_n):
        one("val", k)
    (ds / "data.yaml").write_text("path: .\ntrain: images/train\nval: images/val\nnc: 1\nnames:\n  0: \"red_square\"\n",
                                  encoding="utf-8")


def test_train_export_quantize_predict_eval_pipeline(tmp_path: Path, capsys):
    pytest.importorskip("torch")
    pytest.importorskip("onnx")
    pytest.importorskip("onnxruntime")
    tr = _load_train()
    assert tr.torch is not None
    ds = tmp_path / "dataset"
    _make_dataset(ds)
    run = tmp_path / "run"
    rep = tr.train_model(ds, run, epochs=40, imgsz=64, batch_size=4, base_channels=8, lr=3e-3, seed=0)
    assert rep["ok"] and rep["images"] == 6 and rep["names"] == ["red_square"] and len(rep["losses"]) == 40
    assert rep["final_loss"] < rep["initial_loss"] * 0.6, (rep["initial_loss"], rep["final_loss"])
    assert Path(rep["checkpoint"]).is_file() and (run / "train_report.json").is_file()
    # 导出 ONNX（两个输出 boxes/scores，写 meta）
    ex = tr.export_onnx(run / "best.pt", run / "model.onnx")
    assert ex["ok"] and ex["bytes"] > 10_000 and ex["outputs"]["boxes"][0] == 1
    assert ex["outputs"]["boxes"][-1] == 4 and ex["outputs"]["scores"][-1] == 1
    meta = json.loads((run / "model.onnx.meta.json").read_text(encoding="utf-8"))
    assert meta["names"] == ["red_square"] and meta["imgsz"] == 64 and meta["format"] == "phonectl-yolo-lite"
    # 动态 int8 量化：体积变小、meta 复制、可加载
    qz = tr.quantize_onnx(run / "model.onnx", run / "model.int8.onnx")
    assert qz["ok"] and qz["bytes"] < qz["source_bytes"] and qz["ratio"] < 1.0
    assert (run / "model.int8.onnx.meta.json").is_file()
    # 推理：.pt / .onnx / int8 .onnx 都能检出 red_square
    img = ds / "images/val/img00.png"
    for model_path in (run / "best.pt", run / "model.onnx", run / "model.int8.onnx"):
        pr = tr.predict_image(model_path, img, conf=0.2, nms=0.45)
        assert pr["ok"] and pr["count"] >= 1, model_path
        assert any(o["label"] == "red_square" for o in pr["objects"])
        o = pr["objects"][0]
        assert len(o["box"]) == 4 and o["box"][2] > o["box"][0] and o["score"] >= 0.2
    # 评估：复用 yolo_tool.evaluate（FP32 与 int8 都在 train split 上有不错 mAP）
    ev = tr.eval_model(run / "model.onnx", ds, split="train", conf=0.3, nms=0.45)
    assert ev["ok"] and ev["map50"] >= 0.5 and "red_square" in ev["per_class"]
    ev_q = tr.eval_model(run / "model.int8.onnx", ds, split="train", conf=0.3, nms=0.45)
    assert ev_q["ok"] and ev_q["map50"] >= 0.4
    # CLI smoke：predict / eval-model 打印 JSON
    rc = tr.main(["predict", "--model", str(run / "model.onnx"), "--image", str(img), "--conf", "0.2"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] and out["count"] >= 1
    rc = tr.main(["eval-model", "--model", str(run / "model.onnx"), "--dataset", str(ds), "--split", "train"])
    assert rc == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2["ok"] and out2["map50"] >= 0.5
    # 缺依赖路径：明确报错且 CLI 返回 2
    saved = (tr.torch, tr.nn, tr.F)
    tr.torch = tr.nn = tr.F = None
    try:
        with pytest.raises(RuntimeError) as e:
            tr.train_model(ds, tmp_path / "run2", epochs=1)
        assert "缺少 torch" in str(e.value)
        rc = tr.main(["train", "--dataset", str(ds), "--out", str(tmp_path / "run2")])
        assert rc == 2 and "缺少 torch" in capsys.readouterr().err
    finally:
        tr.torch, tr.nn, tr.F = saved
