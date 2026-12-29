#!/usr/bin/env python3
"""YOLO 数据集工具与评估（M20；避开 Ultralytics AGPL）。

子命令：
  convert  把 Label Studio / COCO / CVAT 标注转换为 YOLO 目录结构 + data.yaml（可顺便按比例切分）
  check    校验 YOLO 数据集（data.yaml、图片、标签范围、类别 id、类别分布）
  split    将平铺 images/ + labels/ 按比例切分为 train/val
  eval     用 YOLOX ONNX 模型在数据集上评估 mAP@0.5 / 每类 AP / 总体 P/R（也导出 JSON 报告）

说明：本工具不做训练/ONNX 导出/量化（训练需 PyTorch/GPU，见 README）；提供数据集准备与评估闭环。
"""
from __future__ import annotations

import argparse
import json
import random
import shutil
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}


def _write_yaml(data: dict[str, Any]) -> str:
    # 简单稳定输出（names 为列表时写成 YAML 列表）
    lines = [f"path: {data.get('path', '.')}", f"train: {data.get('train', 'images/train')}",
             f"val: {data.get('val', 'images/val')}", f"nc: {len(data.get('names', []))}", "names:"]
    for i, n in enumerate(data.get("names", [])):
        lines.append(f"  {i}: {json.dumps(str(n), ensure_ascii=False)}")
    return "\n".join(lines) + "\n"


def _load_yaml(path: Path) -> dict[str, Any]:
    import yaml

    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    names = raw.get("names") or []
    if isinstance(names, dict):
        names = [str(names[k]) for k in sorted(names, key=lambda x: int(x))]
    raw["names"] = [str(x) for x in names]
    return raw


def _yolo_line(cls_id: int, x: float, y: float, w: float, h: float) -> str:
    return f"{int(cls_id)} {max(0.0, min(1.0, x)):.6f} {max(0.0, min(1.0, y)):.6f} {max(0.0, min(1.0, w)):.6f} {max(0.0, min(1.0, h)):.6f}"


def _box_xywh_to_center(x: float, y: float, w: float, h: float, iw: float, ih: float) -> tuple[float, float, float, float]:
    # x,y,w,h 为像素框；转归一化中心点
    return ((x + w / 2) / iw, (y + h / 2) / ih, w / iw, h / ih)


def _class_id(names: list[str], label: str) -> int:
    if label in names:
        return names.index(label)
    names.append(label)
    return len(names) - 1


# ---------- 标注解析 ----------
def parse_labelstudio(doc: Any, images_dir: Path, names: list[str]) -> list[dict[str, Any]]:
    tasks = doc.get("tasks") if isinstance(doc, dict) else doc
    out: list[dict[str, Any]] = []
    for task in tasks or []:
        data = task.get("data") or {}
        image = str(data.get("image") or data.get("image_path") or "")
        if not image:
            continue
        boxes = []
        for ann in task.get("annotations") or []:
            for r in ann.get("result") or []:
                if r.get("type") != "rectangle":
                    continue
                v = r.get("value") or {}
                labels = v.get("rectanglelabels") or v.get("labels") or []
                if not labels:
                    continue
                iw = float(r.get("original_width") or v.get("original_width") or 0)
                ih = float(r.get("original_height") or v.get("original_height") or 0)
                if iw <= 0 or ih <= 0:
                    img_path = images_dir / Path(image).name
                    from PIL import Image

                    with Image.open(img_path) as im:
                        iw, ih = im.size
                # Label Studio 坐标为百分比
                x = float(v.get("x", 0)) / 100.0 * iw
                y = float(v.get("y", 0)) / 100.0 * ih
                w = float(v.get("width", 0)) / 100.0 * iw
                h = float(v.get("height", 0)) / 100.0 * ih
                cid = _class_id(names, str(labels[0]))
                boxes.append(_yolo_line(cid, *_box_xywh_to_center(x, y, w, h, iw, ih)))
        out.append({"image": Path(image).name, "boxes": boxes})
    return out


def parse_coco(doc: dict[str, Any], images_dir: Path, names: list[str]) -> list[dict[str, Any]]:
    cats = {int(c["id"]): str(c["name"]) for c in doc.get("categories") or []}
    by_img: dict[int, list[dict[str, Any]]] = {}
    for a in doc.get("annotations") or []:
        by_img.setdefault(int(a["image_id"]), []).append(a)
    out: list[dict[str, Any]] = []
    for im in doc.get("images") or []:
        iw, ih = float(im.get("width") or 0), float(im.get("height") or 0)
        if iw <= 0 or ih <= 0:
            from PIL import Image

            with Image.open(images_dir / Path(str(im.get("file_name", ""))).name) as pil:
                iw, ih = pil.size
        boxes = []
        for a in by_img.get(int(im["id"]), []):
            cat = a.get("category_id")
            if cat not in cats or "bbox" not in a:
                continue
            x, y, w, h = [float(v) for v in a["bbox"][:4]]  # COCO bbox 已是像素 xywh
            cid = _class_id(names, cats[cat])
            boxes.append(_yolo_line(cid, *_box_xywh_to_center(x, y, w, h, iw, ih)))
        out.append({"image": Path(str(im["file_name"])).name, "boxes": boxes})
    return out


def parse_cvat(xml_text: str, images_dir: Path, names: list[str]) -> list[dict[str, Any]]:
    root = ET.fromstring(xml_text)
    out: list[dict[str, Any]] = []
    for im in root.findall(".//image"):
        iw, ih = float(im.attrib.get("width") or 0), float(im.attrib.get("height") or 0)
        if iw <= 0 or ih <= 0:
            continue
        boxes = []
        for b in im.findall("box"):
            label = b.attrib.get("label") or ""
            if not label:
                continue
            x1, y1 = float(b.attrib["xtl"]), float(b.attrib["ytl"])
            x2, y2 = float(b.attrib["xbr"]), float(b.attrib["ybr"])
            cid = _class_id(names, label)
            boxes.append(_yolo_line(cid, *_box_xywh_to_center(x1, y1, max(0.0, x2 - x1), max(0.0, y2 - y1), iw, ih)))
        out.append({"image": Path(im.attrib.get("name", "")).name, "boxes": boxes})
    return out


def detect_format(p: Path, text: str) -> str:
    if p.suffix.lower() == ".xml" or text.lstrip().startswith("<"):
        return "cvat"
    doc = json.loads(text)
    if isinstance(doc, dict) and "images" in doc and "annotations" in doc:
        return "coco"
    return "labelstudio"


def convert_dataset(annotation: str | Path, images_dir: str | Path, out_dir: str | Path,
                    *, fmt: str = "auto", split: float = 0.8, seed: int = 0) -> dict[str, Any]:
    ap = Path(annotation)
    src_images = Path(images_dir)
    out = Path(out_dir)
    text = ap.read_text(encoding="utf-8")
    f = detect_format(ap, text) if fmt == "auto" else fmt
    names: list[str] = []
    if f == "coco":
        entries = parse_coco(json.loads(text), src_images, names)
    elif f == "cvat":
        entries = parse_cvat(text, src_images, names)
    elif f == "labelstudio":
        entries = parse_labelstudio(json.loads(text), src_images, names)
    else:
        raise ValueError(f"未知标注格式: {f}")
    # 去重合并同名图片
    merged: dict[str, dict[str, Any]] = {}
    for e in entries:
        if e["image"] in merged:
            merged[e["image"]]["boxes"].extend(e["boxes"])
        else:
            merged[e["image"]] = e
    names_list = sorted(merged)
    rng = random.Random(seed)
    rng.shuffle(names_list)
    n = len(names_list)
    n_train = int(round(n * max(0.0, min(1.0, split))))
    if n > 0 and split > 0 and n_train == 0:
        n_train = 1
    train_names, val_names = set(names_list[:n_train]), set(names_list[n_train:])
    for sub in ("images/train", "images/val", "labels/train", "labels/val"):
        (out / sub).mkdir(parents=True, exist_ok=True)
    written = 0
    skipped: list[str] = []
    for name in names_list:
        src = src_images / name
        if not src.is_file():
            skipped.append(name)
            continue
        sub = "train" if name in train_names else "val"
        shutil.copyfile(src, out / "images" / sub / name)
        (out / "labels" / sub / (Path(name).stem + ".txt")).write_text("\n".join(merged[name]["boxes"]) + ("\n" if merged[name]["boxes"] else ""), encoding="utf-8")
        written += 1
    data_yaml = {"path": ".", "train": "images/train", "val": "images/val", "names": names}
    (out / "data.yaml").write_text(_write_yaml(data_yaml), encoding="utf-8")
    return {"ok": True, "format": f, "classes": names, "images": written,
            "train": len(train_names & {x for x in names_list if (src_images / x).is_file()}),
            "val": len(val_names & {x for x in names_list if (src_images / x).is_file()}), "skipped_missing": skipped,
            "out": str(out), "check": check_dataset(out)}


# ---------- check ----------
def check_dataset(dataset: str | Path) -> dict[str, Any]:
    root = Path(dataset)
    yml = root / "data.yaml"
    if not yml.is_file():
        return {"ok": False, "errors": ["missing data.yaml"], "warnings": []}
    data = _load_yaml(yml)
    names = data["names"]
    if not names:
        return {"ok": False, "errors": ["data.yaml 缺少 names"], "warnings": []}
    errors: list[str] = []
    warnings: list[str] = []
    class_counts: dict[str, int] = {n: 0 for n in names}
    box_count = 0
    img_count = 0
    unlabeled = 0

    def scan(split: str, img_rel: str) -> None:
        nonlocal box_count, img_count, unlabeled
        idir = root / img_rel
        ldir = root / "labels" / split
        if not idir.is_dir():
            errors.append(f"缺少图片目录 {idir}")
            return
        imgs = sorted(p for p in idir.iterdir() if p.suffix.lower() in IMAGE_EXTS)
        img_count += len(imgs)
        stems = {p.stem for p in imgs}
        for p in imgs:
            lp = ldir / (p.stem + ".txt")
            if not lp.is_file():
                unlabeled += 1
                continue
            for ln, line in enumerate(lp.read_text(encoding="utf-8").splitlines(), 1):
                if not line.strip():
                    continue
                parts = line.split()
                if len(parts) != 5:
                    errors.append(f"{lp.name}:{ln} 需要 5 列 (cls cx cy w h)")
                    continue
                try:
                    cid = int(float(parts[0]))
                    cx, cy, w, h = [float(x) for x in parts[1:]]
                except ValueError:
                    errors.append(f"{lp.name}:{ln} 非数字")
                    continue
                if cid < 0 or cid >= len(names):
                    errors.append(f"{lp.name}:{ln} 类别 id {cid} 越界（0..{len(names) - 1}）")
                if not (0.0 <= cx <= 1.0 and 0.0 <= cy <= 1.0 and 0.0 < w <= 1.0 and 0.0 < h <= 1.0):
                    errors.append(f"{lp.name}:{ln} 坐标越界: {cx} {cy} {w} {h}")
                if 0 <= cid < len(names):
                    class_counts[names[cid]] += 1
                box_count += 1
        if ldir.is_dir():
            for lp in sorted(ldir.glob("*.txt")):
                if lp.stem not in stems:
                    warnings.append(f"孤立标签（无对应图片）: labels/{split}/{lp.name}")

    scan("train", str(data.get("train") or "images/train"))
    scan("val", str(data.get("val") or "images/val"))
    if img_count == 0:
        errors.append("数据集中没有图片")
    summary = {"ok": not errors, "errors": errors[:100], "error_count": len(errors), "warnings": warnings[:100],
               "images": img_count, "boxes": box_count, "unlabeled_images": unlabeled,
               "classes": names, "class_counts": class_counts}
    return summary


# ---------- split ----------
def split_flat(images_dir: str | Path, labels_dir: str | Path, out_dir: str | Path,
               *, split: float = 0.8, seed: int = 0, names: list[str] | None = None) -> dict[str, Any]:
    src_img = Path(images_dir)
    src_lab = Path(labels_dir)
    out = Path(out_dir)
    files = sorted(p for p in src_img.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXTS)
    if not files:
        raise ValueError("images 目录为空")
    names_list = [p.name for p in files]
    random.Random(seed).shuffle(names_list)
    n_train = max(1 if split > 0 and len(names_list) > 1 else (1 if split >= 1 else 0), int(round(len(names_list) * split)))
    train, val = set(names_list[:n_train]), set(names_list[n_train:])
    for sub in ("images/train", "images/val", "labels/train", "labels/val"):
        (out / sub).mkdir(parents=True, exist_ok=True)
    for name in names_list:
        sub = "train" if name in train else "val"
        shutil.copyfile(src_img / name, out / "images" / sub / name)
        lab = src_lab / (Path(name).stem + ".txt")
        if lab.is_file():
            shutil.copyfile(lab, out / "labels" / sub / lab.name)
    if names is not None:
        (out / "data.yaml").write_text(_write_yaml({"names": names}), encoding="utf-8")
    return {"ok": True, "images": len(files), "train": len(train), "val": len(val), "out": str(out)}


# ---------- eval ----------
def iou_xywh(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    ax1, ay1, aw, ah = a
    bx1, by1, bw, bh = b
    ax2, ay2 = ax1 + aw, ay1 + ah
    bx2, by2 = bx1 + bw, by1 + bh
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    inter = iw * ih
    union = aw * ah + bw * bh - inter
    return inter / union if union > 0 else 0.0


def compute_ap(gt_by_image: dict[str, list[tuple[float, float, float, float]]],
               dets_by_image: dict[str, list[tuple[float, tuple[float, float, float, float]]]],
               iou_thr: float = 0.5) -> dict[str, Any]:
    """单类别 AP（all-point interpolation）。dets: [(score, (cx,cy,w,h))] 归一化。"""
    total_gt = sum(len(v) for v in gt_by_image.values())
    if total_gt == 0 and not any(dets_by_image.values()):
        return {"ap": None, "precision": 0.0, "recall": 0.0, "gt": 0, "tp": 0, "fp": 0}
    all_dets = []
    for img, ds in dets_by_image.items():
        for score, box in ds:
            all_dets.append((float(score), img, box))
    all_dets.sort(key=lambda x: -x[0])
    used: dict[str, list[bool]] = {img: [False] * len(v) for img, v in gt_by_image.items()}
    tp = fp = 0
    prec: list[float] = []
    rec: list[float] = []
    for score, img, box in all_dets:
        gts = gt_by_image.get(img, [])
        best_i, best_iou = -1, 0.0
        for idx, g in enumerate(gts):
            if used[img][idx]:
                continue
            v = iou_xywh(box, g)
            if v > best_iou:
                best_i, best_iou = idx, v
        if best_i >= 0 and best_iou >= iou_thr:
            used[img][best_i] = True
            tp += 1
        else:
            fp += 1
        prec.append(tp / max(1, tp + fp))
        rec.append(tp / total_gt if total_gt else 0.0)
    if total_gt == 0:
        return {"ap": None, "precision": round(prec[-1] if prec else 0.0, 4), "recall": 0.0, "gt": 0, "tp": tp, "fp": fp}
    # all-point 插值 AP
    rec_pts = [0.0] + rec + [1.0]
    prec_pts = [0.0] + prec + [0.0]
    for i in range(len(prec_pts) - 2, -1, -1):
        prec_pts[i] = max(prec_pts[i], prec_pts[i + 1])
    ap = 0.0
    for i in range(1, len(rec_pts)):
        if rec_pts[i] > rec_pts[i - 1]:
            ap += (rec_pts[i] - rec_pts[i - 1]) * prec_pts[i]
    return {"ap": round(ap, 4), "precision": round(prec[-1] if prec else 0.0, 4),
            "recall": round(rec[-1] if rec else 0.0, 4), "gt": total_gt, "tp": tp, "fp": fp}


def load_yolo_labels(path: Path) -> list[tuple[int, tuple[float, float, float, float]]]:
    out = []
    if not path.is_file():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) == 5:
            try:
                out.append((int(float(parts[0])), tuple(float(x) for x in parts[1:5])))  # type: ignore[arg-type]
            except ValueError:
                continue
    return out


def evaluate(dataset: str | Path, *, model: str | None = None, det_config: dict[str, Any] | None = None,
             split: str = "val", conf: float = 0.3, nms: float = 0.45, iou_thr: float = 0.5,
             out_json: str | Path | None = None, detector: Any = None) -> dict[str, Any]:
    root = Path(dataset)
    data = _load_yaml(root / "data.yaml")
    names = data["names"]
    if detector is None:
        from services.vision.yolo_onnx import COCO_NAMES, YoloxOnnxDetector

        labels = names if not set(COCO_NAMES) >= set(names) else COCO_NAMES
        det = YoloxOnnxDetector(model if model is not None else None, labels=labels)
        if not det.available():
            raise RuntimeError("缺少 YOLOX ONNX 模型（设置 --model 或 PHONECTL_YOLO_MODEL）")
    else:
        det = detector
    splits = ["train", "val"] if split == "all" else [split]
    gt_by_cls: dict[int, dict[str, list[tuple[float, float, float, float]]]] = {i: {} for i in range(len(names))}
    det_by_cls: dict[int, dict[str, list[tuple[float, tuple[float, float, float, float]]]]] = {i: {} for i in range(len(names))}
    from PIL import Image

    import numpy as np

    total_images = 0
    for sp in splits:
        idir = root / str(data.get("train") if sp == "train" else data.get("val") or ("images/train" if sp == "train" else "images/val"))
        ldir = root / "labels" / sp
        if not idir.is_dir():
            continue
        for img_path in sorted(p for p in idir.iterdir() if p.suffix.lower() in IMAGE_EXTS):
            total_images += 1
            for cid, box in load_yolo_labels(ldir / (img_path.stem + ".txt")):
                if 0 <= cid < len(names):
                    gt_by_cls[cid].setdefault(img_path.name, []).append(box)
            img = np.array(Image.open(img_path).convert("RGB"))[:, :, ::-1]  # BGR for detector
            res = det.detect(img, threshold=conf, nms=nms)
            H, W = img.shape[:2]
            for o in res.get("objects") or []:
                cid = o.get("class_id")
                if cid is None:
                    lbl = o.get("label")
                    cid = names.index(lbl) if lbl in names else (det_labels_index(det, lbl) if lbl else None)
                if cid is None or not (0 <= int(cid) < len(names)):
                    continue
                x1, y1, x2, y2 = o["box"][:4]
                cx, cy, w, h = (x1 + x2) / 2 / W, (y1 + y2) / 2 / H, (x2 - x1) / W, (y2 - y1) / H
                det_by_cls[int(cid)].setdefault(img_path.name, []).append((float(o.get("score", 0.0)), (cx, cy, w, h)))
    per_class: dict[str, Any] = {}
    aps: list[float] = []
    for cid, name in enumerate(names):
        m = compute_ap(gt_by_cls[cid], det_by_cls[cid], iou_thr=iou_thr)
        per_class[name] = m
        if m["ap"] is not None:
            aps.append(float(m["ap"]))
    result = {"ok": True, "dataset": str(root), "split": split, "images": total_images,
              "conf": conf, "iou_thr": iou_thr, "classes": len(names),
              "map50": round(sum(aps) / len(aps), 4) if aps else 0.0,
              "classes_with_gt": len(aps), "per_class": per_class}
    if out_json:
        Path(out_json).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def det_labels_index(det: Any, lbl: str | None) -> int | None:
    labels = getattr(det, "labels", None) or []
    if lbl in labels:
        return labels.index(lbl)
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="YOLO 数据集工具与 mAP 评估")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("convert")
    c.add_argument("--annotations", required=True)
    c.add_argument("--images-dir", required=True)
    c.add_argument("--out", required=True)
    c.add_argument("--format", default="auto", choices=["auto", "labelstudio", "coco", "cvat"])
    c.add_argument("--split", type=float, default=0.8)
    c.add_argument("--seed", type=int, default=0)
    ck = sub.add_parser("check")
    ck.add_argument("--dataset", required=True)
    ck.add_argument("--json", action="store_true")
    sp = sub.add_parser("split")
    sp.add_argument("--images-dir", required=True)
    sp.add_argument("--labels-dir", required=True)
    sp.add_argument("--out", required=True)
    sp.add_argument("--split", type=float, default=0.8)
    sp.add_argument("--seed", type=int, default=0)
    sp.add_argument("--names", default="", help="逗号分隔类别名（写入 data.yaml）")
    ev = sub.add_parser("eval")
    ev.add_argument("--dataset", required=True)
    ev.add_argument("--model", default=None)
    ev.add_argument("--split", default="val", choices=["train", "val", "all"])
    ev.add_argument("--conf", type=float, default=0.3)
    ev.add_argument("--nms", type=float, default=0.45)
    ev.add_argument("--iou", type=float, default=0.5)
    ev.add_argument("--out", default=None)
    args = ap.parse_args(argv)
    if args.cmd == "convert":
        res = convert_dataset(args.annotations, args.images_dir, args.out, fmt=args.format, split=args.split, seed=args.seed)
        res["check"] = check_dataset(args.out)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["check"]["ok"] else 1
    if args.cmd == "check":
        res = check_dataset(args.dataset)
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            print(f"images={res.get('images')} boxes={res.get('boxes')} errors={res.get('error_count')} "
                  f"warnings={len(res.get('warnings', []))} classes={res.get('classes')}")
            for e in res.get("errors", [])[:10]:
                print("  ERR:", e)
        return 0 if res.get("ok") else 1
    if args.cmd == "split":
        names = [x.strip() for x in args.names.split(",") if x.strip()] or None
        res = split_flat(args.images_dir, args.labels_dir, args.out, split=args.split, seed=args.seed, names=names)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "eval":
        try:
            res = evaluate(args.dataset, model=args.model, split=args.split, conf=args.conf, nms=args.nms,
                           iou_thr=args.iou, out_json=args.out)
        except Exception as exc:  # noqa: BLE001
            print(f"eval 失败: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 2
        print(json.dumps({k: res[k] for k in ("ok", "images", "map50", "classes_with_gt")}, ensure_ascii=False))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
