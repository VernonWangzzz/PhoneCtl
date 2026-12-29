from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("yolo_tool", ROOT / "tools" / "yolo-train" / "yolo_tool.py")
assert _spec and _spec.loader
yt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(yt)


def _img(path: Path, size=(200, 100), color=(200, 10, 10)):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path)


def test_convert_labelstudio_coco_cvat_and_check(tmp_path: Path):
    imgs = tmp_path / "raw"
    for n in ("a.png", "b.png", "c.jpg"):
        _img(imgs / n)
    # Label Studio：百分比坐标，a: 框 50%x50%（中左），class person；b: 20%x20% dog
    ls = [{"data": {"image": "a.png"}, "annotations": [{"result": [
        {"type": "rectangle", "original_width": 200, "original_height": 100,
         "value": {"x": 10, "y": 20, "width": 50, "height": 50, "rectanglelabels": ["person"]}}]}]},
          {"data": {"image": "b.png"}, "annotations": [{"result": [
              {"type": "rectangle", "original_width": 200, "original_height": 100,
               "value": {"x": 0, "y": 0, "width": 20, "height": 20, "rectanglelabels": ["dog"]}}]}]}]
    (tmp_path / "ls.json").write_text(json.dumps(ls), encoding="utf-8")
    out = tmp_path / "ds-ls"
    res = yt.convert_dataset(tmp_path / "ls.json", imgs, out, split=0.5, seed=0)
    assert res["ok"] and res["format"] == "labelstudio" and res["classes"] == ["person", "dog"]
    assert res["images"] == 2 and res["train"] + res["val"] == 2
    assert res["check"]["ok"] is True and res["check"]["boxes"] == 2
    yml = (out / "data.yaml").read_text(encoding="utf-8")
    assert "nc: 2" in yml and '"person"' in yml
    # 找 a.png 的标签检查坐标换算：x=10% w=50% -> cx=.35 cy=.45 w=.5 h=.5
    labels = list((out / "labels").rglob("a.txt"))
    assert len(labels) == 1
    parts = labels[0].read_text().split()
    assert parts[0] == "0" and abs(float(parts[1]) - 0.35) < 1e-4 and abs(float(parts[3]) - 0.5) < 1e-4
    # COCO
    coco = {"images": [{"id": 1, "file_name": "c.jpg", "width": 200, "height": 100}],
            "categories": [{"id": 7, "name": "cat"}],
            "annotations": [{"id": 1, "image_id": 1, "category_id": 7, "bbox": [50, 20, 100, 50]}]}
    (tmp_path / "coco.json").write_text(json.dumps(coco), encoding="utf-8")
    out2 = tmp_path / "ds-coco"
    r2 = yt.convert_dataset(tmp_path / "coco.json", imgs, out2, split=1.0)
    assert r2["format"] == "coco" and r2["classes"] == ["cat"] and r2["check"]["ok"]
    lab = (out2 / "labels" / "train" / "c.txt").read_text().split()
    assert lab[0] == "0" and abs(float(lab[1]) - 0.5) < 1e-4 and abs(float(lab[2]) - 0.45) < 1e-4
    # CVAT xml
    xml = ('<annotations><image id="0" name="a.png" width="200" height="100">'
           '<box label="person" xtl="20" ytl="10" xbr="120" ybr="60"/></image></annotations>')
    (tmp_path / "cvat.xml").write_text(xml, encoding="utf-8")
    out3 = tmp_path / "ds-cvat"
    r3 = yt.convert_dataset(tmp_path / "cvat.xml", imgs, out3, split=1.0)
    assert r3["format"] == "cvat" and r3["classes"] == ["person"] and r3["check"]["ok"]
    # 缺图跳过
    (tmp_path / "ls-missing.json").write_text(json.dumps([{"data": {"image": "nope.png"}, "annotations": []}]), encoding="utf-8")
    r4 = yt.convert_dataset(tmp_path / "ls-missing.json", imgs, tmp_path / "ds-miss")
    assert r4["skipped_missing"] == ["nope.png"] and r4["check"]["ok"] is False


def test_check_detects_bad_labels(tmp_path: Path):
    d = tmp_path / "ds"
    _img(d / "images" / "train" / "x.png")
    (d / "labels" / "train").mkdir(parents=True)
    (d / "labels" / "train" / "x.txt").write_text("0 0.5 0.5 0.2 0.2\n5 0.5 0.5 0.2 0.2\n0 1.2 0.5 0.2 0.2\nbad line\n", encoding="utf-8")
    (d / "data.yaml").write_text("path: .\ntrain: images/train\nval: images/val\nnc: 1\nnames:\n  0: person\n", encoding="utf-8")
    res = yt.check_dataset(d)
    assert res["ok"] is False and res["error_count"] >= 3
    joined = " ".join(res["errors"])
    assert "类别 id 5 越界" in joined and "坐标越界" in joined and "5 列" in joined and "缺少图片目录" in joined
    assert res["boxes"] == 3 and res["class_counts"]["person"] == 2


def test_split_flat(tmp_path: Path):
    imgs, labs = tmp_path / "images", tmp_path / "labels"
    labs.mkdir()
    for i in range(10):
        _img(imgs / f"im{i}.png")
        (labs / f"im{i}.txt").write_text(f"0 0.5 0.5 0.2 0.2\n", encoding="utf-8")
    res = yt.split_flat(imgs, labs, tmp_path / "split", split=0.8, seed=42, names=["person"])
    assert res["images"] == 10 and res["train"] == 8 and res["val"] == 2
    assert len(list((tmp_path / "split" / "images" / "train").glob("*.png"))) == 8
    assert len(list((tmp_path / "split" / "labels" / "val").glob("*.txt"))) == 2
    assert "images/val" in (tmp_path / "split" / "data.yaml").read_text()
    # 确定性
    res2 = yt.split_flat(imgs, labs, tmp_path / "split2", split=0.8, seed=42)
    assert sorted(p.name for p in (tmp_path / "split2" / "images" / "val").glob("*")) == sorted(p.name for p in (tmp_path / "split" / "images" / "val").glob("*"))


def test_iou_and_compute_ap_metrics():
    assert abs(yt.iou_xywh((0, 0, 1, 1), (0, 0, 1, 1)) - 1.0) < 1e-9
    assert yt.iou_xywh((0, 0, 1, 1), (2, 2, 1, 1)) == 0.0
    assert abs(yt.iou_xywh((0, 0, 2, 2), (1, 1, 2, 2)) - (1 / 7)) < 1e-9
    gt = {"a": [(0.5, 0.5, 0.2, 0.2)], "b": [(0.5, 0.5, 0.2, 0.2)]}
    # 两个 GT 全部被高分命中，另有一个低分误检
    dets = {"a": [(0.9, (0.5, 0.5, 0.2, 0.2))], "b": [(0.8, (0.5, 0.5, 0.2, 0.2)), (0.1, (0.1, 0.1, 0.05, 0.05))]}
    m = yt.compute_ap(gt, dets, iou_thr=0.5)
    assert m["gt"] == 2 and m["tp"] == 2 and m["fp"] == 1
    assert abs(m["ap"] - 1.0) < 1e-6 and m["recall"] == 1.0
    # 重复检测：同图两个框匹配同一 GT → 第二个 FP
    dets_dup = {"a": [(0.9, (0.5, 0.5, 0.2, 0.2)), (0.8, (0.5, 0.5, 0.2, 0.2))], "b": []}
    m2 = yt.compute_ap({"a": [(0.5, 0.5, 0.2, 0.2)], "b": []}, dets_dup)
    assert m2["tp"] == 1 and m2["fp"] == 1 and abs(m2["ap"] - 1.0) < 1e-6
    # 完全未检出 → AP 0
    m3 = yt.compute_ap({"a": [(0.5, 0.5, 0.2, 0.2)]}, {})
    assert m3["ap"] == 0.0 and m3["recall"] == 0.0
    # 无 GT 有误检 → ap None, fp 记数
    m4 = yt.compute_ap({}, {"a": [(0.5, (0.5, 0.5, 0.2, 0.2))]})
    assert m4["ap"] is None and m4["fp"] == 1


def test_cli_check_convert(tmp_path: Path, capsys):
    imgs = tmp_path / "raw"
    _img(imgs / "a.png")
    ls = [{"data": {"image": "a.png"}, "annotations": [{"result": [
        {"type": "rectangle", "original_width": 200, "original_height": 100,
         "value": {"x": 10, "y": 10, "width": 30, "height": 30, "rectanglelabels": ["person"]}}]}]}]
    ap = tmp_path / "ls.json"
    ap.write_text(json.dumps(ls))
    out = tmp_path / "ds"
    r = subprocess.run([str(Path(__import__("sys").executable)), str(ROOT / "tools" / "yolo-train" / "yolo_tool.py"),
                        "convert", "--annotations", str(ap), "--images-dir", str(imgs), "--out", str(out), "--split", "1.0"],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    res = json.loads(r.stdout)
    assert res["check"]["ok"] is True and res["images"] == 1
    r2 = subprocess.run([str(Path(__import__("sys").executable)), str(ROOT / "tools" / "yolo-train" / "yolo_tool.py"),
                         "check", "--dataset", str(out), "--json"], capture_output=True, text=True, timeout=30)
    assert r2.returncode == 0 and json.loads(r2.stdout)["ok"] is True


class _FakeDetector:
    labels = ["person", "dog"]

    def detect(self, img, *, threshold=0.3, nms=0.45):
        return {"objects": [{"label": "person", "class_id": 0, "score": 0.9, "box": [20, 10, 60, 50]}]}


def test_evaluate_with_fake_detector(tmp_path: Path):
    d = tmp_path / "ds"
    _img(d / "images" / "val" / "x.png", size=(200, 100))
    (d / "labels" / "val").mkdir(parents=True)
    # 框 x1=20 y1=10 w=40 h=40 → cx=.2 cy=.3 w=.2 h=.4
    (d / "labels" / "val" / "x.txt").write_text("0 0.2 0.3 0.2 0.4\n", encoding="utf-8")
    _img(d / "images" / "train" / "y.png", size=(200, 100))
    (d / "labels" / "train").mkdir(parents=True)
    (d / "labels" / "train" / "y.txt").write_text("", encoding="utf-8")
    (d / "data.yaml").write_text("path: .\ntrain: images/train\nval: images/val\nnc: 2\nnames:\n  0: person\n  1: dog\n", encoding="utf-8")
    out = tmp_path / "eval.json"
    res = yt.evaluate(d, detector=_FakeDetector(), split="val", out_json=out)
    assert res["ok"] and res["images"] == 1 and res["classes"] == 2
    assert res["classes_with_gt"] == 1 and abs(res["map50"] - 1.0) < 1e-6
    assert res["per_class"]["person"]["ap"] == 1.0 and res["per_class"]["dog"]["ap"] is None
    assert json.loads(out.read_text())["map50"] == res["map50"]
