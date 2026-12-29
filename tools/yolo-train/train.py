#!/usr/bin/env python3
"""轻量 YOLO 风格检测器训练 / ONNX 导出 / int8 量化 / 推理 / 评估（tools/yolo-train）。

定位（如实）：这是**可自训练的轻量 anchor-free 单阶段检测器**（无 Mosaic/SimOTA，非 YOLOX 官方实现），
沿用 YOLO 数据集目录（`data.yaml` + `images/{train,val}` + `labels/{train,val}`，归一化 cx cy w h），
训练 → 导出 ONNX → onnxruntime 动态 int8 量化 → 用 `yolo_tool.evaluate` 算 mAP@0.5 的完整闭环。
输出的 ONNX 是自有格式（两个输出：`boxes` 归一化 xyxy [B,N,4]、`scores` [B,N,C]），
与 `services/vision` 的 YOLOX-Tiny ONNX 解码格式不同，不能直接替换。

依赖（可选 extra `[train]`）：`torch`、`onnx`、`onnxruntime`；未安装时本脚本给出明确报错（CLI `--help` 仍可用）。

子命令：
  train      训练（写 best.pt + train_report.json）
  export     把 .pt 导出 ONNX（opset 17，写 <onnx>.meta.json）
  quantize   onnxruntime 动态 int8 量化（写 <out>.meta.json）
  predict    单图推理（.pt 或 .onnx），输出 JSON 框
  eval-model 在 YOLO 数据集上评估 mAP@0.5（复用 yolo_tool.evaluate）
"""
from __future__ import annotations

import argparse
import json
import math
import random
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    import torch
    import torch.nn as nn
    import torch.nn.functional as F
    _TORCH_ERROR = ""
except Exception as exc:  # noqa: BLE001
    torch = None  # type: ignore[assignment]
    nn = None  # type: ignore[assignment]
    F = None  # type: ignore[assignment]
    _TORCH_ERROR = f"{type(exc).__name__}: {exc}"

_Module = nn.Module if nn is not None else object
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}
META_VERSION = 1
STRIDES = (8, 16, 32)


def _require_torch() -> None:
    if torch is None or nn is None or F is None:
        raise RuntimeError(f"缺少 torch（pip install torch）: {_TORCH_ERROR}")


class _ConvBNSiLU(_Module):  # type: ignore[misc,valid-type]
    def __init__(self, cin: int, cout: int, k: int = 3, s: int = 1):
        if nn is None:
            raise RuntimeError(f"缺少 torch: {_TORCH_ERROR}")
        super().__init__()
        self.conv = nn.Conv2d(cin, cout, k, s, k // 2, bias=False)
        self.bn = nn.BatchNorm2d(cout)
        self.act = nn.SiLU(inplace=True)

    def forward(self, x: Any) -> Any:
        return self.act(self.bn(self.conv(x)))


class YoloLiteNet(_Module):  # type: ignore[misc,valid-type]
    """轻量 anchor-free 检测器：3 尺度（stride 8/16/32），每 cell 预测 (tx,ty,tw,th) + C 类分数。"""

    def __init__(self, num_classes: int, base_channels: int = 16):
        if nn is None:
            raise RuntimeError(f"缺少 torch: {_TORCH_ERROR}")
        super().__init__()
        c = int(base_channels)
        self.num_classes = int(num_classes)
        self.base_channels = c
        self.stem = _ConvBNSiLU(3, c, 3, 2)       # /2
        self.d4 = _ConvBNSiLU(c, c, 3, 2)         # /4
        self.d8 = nn.Sequential(_ConvBNSiLU(c, 2 * c, 3, 2), _ConvBNSiLU(2 * c, 2 * c, 3, 1))
        self.d16 = nn.Sequential(_ConvBNSiLU(2 * c, 4 * c, 3, 2), _ConvBNSiLU(4 * c, 4 * c, 3, 1))
        self.d32 = nn.Sequential(_ConvBNSiLU(4 * c, 4 * c, 3, 2), _ConvBNSiLU(4 * c, 4 * c, 3, 1))
        h = 2 * c
        self.lat8 = nn.Conv2d(2 * c, h, 1)
        self.lat16 = nn.Conv2d(4 * c, h, 1)
        self.lat32 = nn.Conv2d(4 * c, h, 1)
        self.fuse8 = _ConvBNSiLU(h, h, 3, 1)
        self.fuse16 = _ConvBNSiLU(h, h, 3, 1)
        self.fuse32 = _ConvBNSiLU(h, h, 3, 1)
        self.heads = nn.ModuleList()
        for _ in range(3):
            self.heads.append(nn.Sequential(
                _ConvBNSiLU(h, h, 3, 1),
                nn.Conv2d(h, 4 + self.num_classes, 1),
            ))

    def forward_raw(self, x: Any) -> list[Any]:
        x2 = self.stem(x)
        x4 = self.d4(x2)
        x8 = self.d8(x4)
        x16 = self.d16(x8)
        x32 = self.d32(x16)
        p32 = self.lat32(x32)
        p16 = self.lat16(x16) + F.interpolate(p32, size=x16.shape[-2:], mode="nearest")
        p8 = self.lat8(x8) + F.interpolate(p16, size=x8.shape[-2:], mode="nearest")
        outs = []
        for i, (feat, stride) in enumerate(((self.fuse8(p8), 8), (self.fuse16(p16), 16), (self.fuse32(p32), 32))):
            raw = self.heads[i](feat)  # [B, 4+C, H, W]
            outs.append((raw, stride))
        return outs

    def forward(self, x: Any) -> Any:
        """解码后的推理输出：(boxes [B,N,4] 归一化 xyxy, scores [B,N,C] sigmoid)。"""
        outs = self.forward_raw(x)
        boxes_all, scores_all = [], []
        for raw, stride in outs:
            b, c, h, w = raw.shape
            reg = raw[:, :4]           # tx,ty,tw,th
            cls = raw[:, 4:]           # logits
            # grid
            gy, gx = torch.meshgrid(torch.arange(h, device=x.device), torch.arange(w, device=x.device), indexing="ij")
            tx = torch.sigmoid(reg[:, 0])  # [B,H,W]
            ty = torch.sigmoid(reg[:, 1])
            tw = torch.exp(torch.clamp(reg[:, 2], -6.0, 6.0)) * stride / float(x.shape[-1])
            th = torch.exp(torch.clamp(reg[:, 3], -6.0, 6.0)) * stride / float(x.shape[-2])
            cx = (gx.unsqueeze(0) + tx) * stride / float(x.shape[-1])
            cy = (gy.unsqueeze(0) + ty) * stride / float(x.shape[-2])
            x1 = torch.clamp(cx - tw / 2.0, 0.0, 1.0)
            y1 = torch.clamp(cy - th / 2.0, 0.0, 1.0)
            x2 = torch.clamp(cx + tw / 2.0, 0.0, 1.0)
            y2 = torch.clamp(cy + th / 2.0, 0.0, 1.0)
            boxes = torch.stack([x1, y1, x2, y2], dim=-1).reshape(b, h * w, 4)
            sc = torch.sigmoid(cls.permute(0, 2, 3, 1).reshape(b, h * w, self.num_classes))
            boxes_all.append(boxes)
            scores_all.append(sc)
        return torch.cat(boxes_all, dim=1), torch.cat(scores_all, dim=1)


class _ExportWrapper(_Module):  # type: ignore[misc,valid-type]
    def __init__(self, model: Any):
        super().__init__()
        self.model = model

    def forward(self, x: Any) -> Any:
        return self.model(x)


# ------------------------------------------------------------------ 工具
def _load_meta(path: Path) -> dict[str, Any]:
    mp = path.with_name(path.name + ".meta.json")
    if not mp.is_file():
        raise RuntimeError(f"缺少模型元数据 {mp}（export/quantize 时生成）")
    return json.loads(mp.read_text(encoding="utf-8"))


def _write_meta(model_path: Path, meta: dict[str, Any]) -> Path:
    mp = model_path.with_name(model_path.name + ".meta.json")
    mp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return mp


def _names_from_dataset(dataset: Path) -> list[str]:
    # yolo_tool.py 在 tools/yolo-train/ 下不是 Python 包，直接按文件加载
    import importlib.util

    yt = Path(__file__).resolve().with_name("yolo_tool.py")
    spec = importlib.util.spec_from_file_location("_yolo_tool", yt)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod._load_yaml(dataset / "data.yaml")["names"]


def _yolo_tool_mod() -> Any:
    import importlib.util

    yt = Path(__file__).resolve().with_name("yolo_tool.py")
    spec = importlib.util.spec_from_file_location("_yolo_tool", yt)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load_split(dataset: str | Path, split: str, imgsz: int, names: list[str]) -> list[dict[str, Any]]:
    """读取 YOLO 数据集一个 split；图像简单拉伸到 imgsz×imgsz（YOLO 框为归一化坐标，不受拉伸影响）。"""
    from PIL import Image

    root = Path(dataset)
    idir = root / "images" / split
    ldir = root / "labels" / split
    if not idir.is_dir():
        raise RuntimeError(f"缺少图片目录: {idir}")
    items: list[dict[str, Any]] = []
    for img_path in sorted(p for p in idir.iterdir() if p.suffix.lower() in IMAGE_EXTS):
        im = Image.open(img_path).convert("RGB").resize((int(imgsz), int(imgsz)), Image.BILINEAR)
        import numpy as np

        x = np.asarray(im, dtype=np.float32).transpose(2, 0, 1) / 255.0
        boxes: list[list[float]] = []
        classes: list[int] = []
        lp = ldir / (img_path.stem + ".txt")
        if lp.is_file():
            for line in lp.read_text(encoding="utf-8").splitlines():
                parts = line.split()
                if len(parts) < 5:
                    continue
                try:
                    cid = int(float(parts[0]))
                    cx, cy, w, h = (float(v) for v in parts[1:5])
                except ValueError:
                    continue
                if 0 <= cid < len(names):
                    boxes.append([cx, cy, w, h])
                    classes.append(cid)
        items.append({"name": img_path.name, "path": str(img_path), "image": x,
                      "boxes": boxes, "classes": classes})
    return items


def _build_targets(boxes: list[list[float]], classes: list[int], imgsz: int,
                   grids: list[tuple[int, int, int]], num_classes: int) -> tuple[Any, Any, Any]:
    """按 GT 中心所在 cell 分配（最近尺度的 log 比例），返回每尺度 (cls_t, reg_t, mask_t)。"""
    c_t = [torch.zeros((h, w, num_classes), dtype=torch.float32) for (_, h, w) in grids]
    r_t = [torch.zeros((h, w, 4), dtype=torch.float32) for (_, h, w) in grids]
    m_t = [torch.zeros((h, w), dtype=torch.float32) for (_, h, w) in grids]
    for box, cid in zip(boxes, classes):
        cx, cy, w, h = box
        size_px = max(w, h) * imgsz
        best = min(range(len(grids)), key=lambda i: abs(math.log(max(size_px, 1e-3) / grids[i][0])))
        stride, gh, gw = grids[best]
        gx = cx * imgsz
        gy = cy * imgsz
        j = min(gw - 1, max(0, int(gx // stride)))
        i = min(gh - 1, max(0, int(gy // stride)))
        if m_t[best][i, j] > 0:
            continue  # 同 cell 只保留第一个 GT
        tx = gx / stride - j
        ty = gy / stride - i
        tw = math.log(max(w * imgsz / stride, 1e-3))
        th = math.log(max(h * imgsz / stride, 1e-3))
        r_t[best][i, j] = torch.tensor([tx, ty, tw, th], dtype=torch.float32)
        c_t[best][i, j, cid] = 1.0
        m_t[best][i, j] = 1.0
    return c_t, r_t, m_t


def _batch_loss(model: Any, images: Any, targets: list[dict[str, Any]], imgsz: int, pos_weight: float = 5.0,
                reg_weight: float = 5.0) -> Any:
    _require_torch()
    outs = model.forward_raw(images)
    grids = [(stride, images.shape[-2] // stride, images.shape[-1] // stride) for _, stride in outs]
    b = images.shape[0]
    cls_t = [[torch.zeros((gh, gw, model.num_classes)) for (_, gh, gw) in grids] for _ in range(b)]
    reg_t = [[torch.zeros((gh, gw, 4)) for (_, gh, gw) in grids] for _ in range(b)]
    msk_t = [[torch.zeros((gh, gw)) for (_, gh, gw) in grids] for _ in range(b)]
    for bi, t in enumerate(targets):
        ct, rt, mt = _build_targets(t["boxes"], t["classes"], imgsz, grids, model.num_classes)
        for li in range(len(grids)):
            cls_t[bi][li] = ct[li]
            reg_t[bi][li] = rt[li]
            msk_t[bi][li] = mt[li]
    cls_loss = 0.0
    reg_loss = 0.0
    for li, (raw, stride) in enumerate(outs):
        # raw: [B, 4+C, H, W] -> [B, H, W, ...]
        raw_nhwc = raw.permute(0, 2, 3, 1)
        reg = raw_nhwc[..., :4]
        logits = raw_nhwc[..., 4:]
        t_cls = torch.stack([cls_t[bi][li] for bi in range(b)])
        t_reg = torch.stack([reg_t[bi][li] for bi in range(b)])
        t_msk = torch.stack([msk_t[bi][li] for bi in range(b)])
        bce = F.binary_cross_entropy_with_logits(logits, t_cls, reduction="none")
        w = 1.0 + (pos_weight - 1.0) * t_cls
        cls_loss = cls_loss + (bce * w).mean()
        if t_msk.sum() > 0:
            pred_t = torch.stack([torch.sigmoid(reg[..., 0]), torch.sigmoid(reg[..., 1]),
                                  reg[..., 2], reg[..., 3]], dim=-1)
            diff = torch.abs(pred_t - t_reg) * t_msk.unsqueeze(-1)
            reg_loss = reg_loss + diff.sum() / (t_msk.sum() * 4.0)
    return cls_loss / float(len(outs)) + reg_weight * (reg_loss / float(len(outs)))


# ------------------------------------------------------------------ 推理 / NMS
def _nms(boxes: list[list[float]], scores: list[float], iou_thr: float) -> list[int]:
    order = sorted(range(len(scores)), key=lambda i: -scores[i])
    keep: list[int] = []
    while order:
        i = order.pop(0)
        keep.append(i)
        bi = boxes[i]
        rest = []
        for j in order:
            bj = boxes[j]
            ix1, iy1 = max(bi[0], bj[0]), max(bi[1], bj[1])
            ix2, iy2 = min(bi[2], bj[2]), min(bi[3], bj[3])
            iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
            inter = iw * ih
            ai = max(0.0, bi[2] - bi[0]) * max(0.0, bi[3] - bi[1])
            aj = max(0.0, bj[2] - bj[0]) * max(0.0, bj[3] - bj[1])
            iou = inter / (ai + aj - inter + 1e-9)
            if iou <= iou_thr:
                rest.append(j)
        order = rest
    return keep


def _postprocess(boxes: Any, scores: Any, *, names: list[str], orig_w: int, orig_h: int,
                 conf: float = 0.3, nms_iou: float = 0.45) -> list[dict[str, Any]]:
    """boxes [N,4] 归一化 xyxy；scores [N,C] → 检测框（原图像素坐标）。"""
    import numpy as np

    bx = boxes.detach().cpu().numpy() if hasattr(boxes, "detach") else np.asarray(boxes)
    sc = scores.detach().cpu().numpy() if hasattr(scores, "detach") else np.asarray(scores)
    out: list[dict[str, Any]] = []
    if bx.size == 0 or sc.size == 0:
        return out
    for ci in range(sc.shape[-1]):
        cs = sc[:, ci]
        idx = np.where(cs >= conf)[0]
        for i in idx:
            b = bx[i]
            out.append({"class_id": ci, "label": names[ci] if ci < len(names) else str(ci),
                        "score": float(cs[i]),
                        "box_norm": [float(v) for v in b],
                        "box": [float(b[0]) * orig_w, float(b[1]) * orig_h,
                                float(b[2]) * orig_w, float(b[3]) * orig_h]})
    if not out:
        return out
    keep = _nms([o["box_norm"] for o in out], [o["score"] for o in out], nms_iou)
    return [out[i] for i in keep]


class _Inference:
    """统一 .pt / .onnx 推理接口。"""

    def __init__(self, model_path: str | Path, meta: dict[str, Any] | None = None):
        self.path = Path(model_path)
        self.kind = "onnx" if self.path.suffix.lower() == ".onnx" else "torch"
        ckpt: Any = None
        if self.kind == "torch":
            _require_torch()
            ckpt = torch.load(str(self.path), map_location="cpu", weights_only=False)
            self.meta = meta or ckpt.get("meta") or _load_meta(self.path)
        else:
            self.meta = meta or _load_meta(self.path)
        self.imgsz = int(self.meta["imgsz"])
        self.names: list[str] = list(self.meta["names"])
        self.base_channels = int(self.meta.get("base_channels", 16))
        self._sess = None
        self._model = None
        if self.kind == "onnx":
            import onnxruntime as ort

            self._sess = ort.InferenceSession(str(self.path), providers=["CPUExecutionProvider"])
        else:
            m = YoloLiteNet(len(self.names), self.base_channels)
            m.load_state_dict(ckpt["state_dict"])
            m.eval()
            self._model = m

    def predict_bgr(self, img_bgr: Any, *, conf: float = 0.3, nms: float = 0.45) -> list[dict[str, Any]]:
        import numpy as np
        from PIL import Image

        h, w = img_bgr.shape[:2]
        rgb = img_bgr[:, :, ::-1]
        im = Image.fromarray(rgb).convert("RGB").resize((self.imgsz, self.imgsz), Image.BILINEAR)
        x = (np.asarray(im, dtype=np.float32).transpose(2, 0, 1) / 255.0)[None, ...]
        if self.kind == "onnx":
            assert self._sess is not None
            inp = self._sess.get_inputs()[0].name
            boxes, scores = self._sess.run(None, {inp: x})
            boxes, scores = boxes[0], scores[0]
        else:
            assert self._model is not None
            with torch.no_grad():
                b, s = self._model(torch.from_numpy(x))
            boxes, scores = b[0], s[0]
        return _postprocess(boxes, scores, names=self.names, orig_w=w, orig_h=h, conf=conf, nms_iou=nms)

    def detect(self, img_bgr: Any, threshold: float = 0.3, nms: float = 0.45) -> dict[str, Any]:
        """适配 yolo_tool.evaluate(detector=...) 的接口。"""
        return {"objects": self.predict_bgr(img_bgr, conf=threshold, nms=nms)}


# ------------------------------------------------------------------ 子命令实现
def train_model(dataset: str | Path, out_dir: str | Path, *, epochs: int = 20, imgsz: int = 64,
                batch_size: int = 4, base_channels: int = 16, lr: float = 3e-3, seed: int = 0,
                log: Any = None) -> dict[str, Any]:
    _require_torch()
    root = Path(dataset)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    names = _names_from_dataset(root)
    if not names:
        raise RuntimeError("data.yaml 缺少 names")
    train_items = load_split(root, "train", imgsz, names)
    if not train_items:
        raise RuntimeError("没有训练图片（images/train）")
    rng = random.Random(seed)
    torch.manual_seed(seed)
    model = YoloLiteNet(len(names), base_channels)
    opt = torch.optim.AdamW(model.parameters(), lr=lr)
    import numpy as np

    t0 = time.time()
    losses: list[float] = []
    for ep in range(int(epochs)):
        rng.shuffle(train_items)
        ep_loss = 0.0
        nb = 0
        for i in range(0, len(train_items), int(batch_size)):
            chunk = train_items[i:i + int(batch_size)]
            imgs = []
            tgts = []
            for it in chunk:
                x = it["image"].copy()
                boxes = [list(b) for b in it["boxes"]]
                classes = list(it["classes"])
                if rng.random() < 0.5:  # 随机水平翻转（同步翻框）
                    x = x[:, :, ::-1].copy()
                    boxes = [[1.0 - b[0], b[1], b[2], b[3]] for b in boxes]
                imgs.append(x)
                tgts.append({"boxes": boxes, "classes": classes})
            batch = torch.from_numpy(np.stack(imgs))
            loss = _batch_loss(model, batch, tgts, imgsz)
            opt.zero_grad()
            loss.backward()
            opt.step()
            ep_loss += float(loss.item())
            nb += 1
        mean_loss = ep_loss / max(1, nb)
        losses.append(round(mean_loss, 6))
        if log:
            log(f"epoch {ep + 1}/{epochs} loss={mean_loss:.5f}")
    ckpt_path = out / "best.pt"
    meta = {"format": "phonectl-yolo-lite", "version": META_VERSION, "imgsz": int(imgsz),
            "names": names, "base_channels": int(base_channels)}
    torch.save({"state_dict": model.state_dict(), "meta": meta}, str(ckpt_path))
    report = {"ok": True, "dataset": str(root), "epochs": int(epochs), "imgsz": int(imgsz),
              "batch_size": int(batch_size), "base_channels": int(base_channels), "names": names,
              "images": len(train_items), "losses": losses, "final_loss": losses[-1] if losses else None,
              "initial_loss": losses[0] if losses else None,
              "duration_ms": int((time.time() - t0) * 1000), "checkpoint": str(ckpt_path),
              "format": "phonectl-yolo-lite (轻量 anchor-free；非 YOLOX 官方实现)"}
    (out / "train_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def export_onnx(ckpt: str | Path, out_onnx: str | Path, *, opset: int = 17) -> dict[str, Any]:
    _require_torch()
    try:
        import onnx  # noqa: F401
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"缺少 onnx（pip install onnx）: {exc}") from exc
    ckpt_p = Path(ckpt)
    data = torch.load(str(ckpt_p), map_location="cpu", weights_only=False)
    meta = data["meta"]
    model = YoloLiteNet(len(meta["names"]), int(meta.get("base_channels", 16)))
    model.load_state_dict(data["state_dict"])
    model.eval()
    wrapper = _ExportWrapper(model)
    dummy = torch.zeros(1, 3, int(meta["imgsz"]), int(meta["imgsz"]), dtype=torch.float32)
    out_p = Path(out_onnx)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    torch.onnx.export(wrapper, dummy, str(out_p), opset_version=int(opset), input_names=["images"],
                      output_names=["boxes", "scores"],
                      dynamic_axes={"images": {0: "batch"}, "boxes": {0: "batch"}, "scores": {0: "batch"}},
                      dynamo=False)
    import onnx

    onnx.checker.check_model(str(out_p))
    import onnxruntime as ort

    sess = ort.InferenceSession(str(out_p), providers=["CPUExecutionProvider"])
    boxes, scores = sess.run(None, {"images": dummy.numpy()})
    assert boxes.shape[0] == 1 and boxes.shape[-1] == 4 and scores.shape[-1] == len(meta["names"])
    _write_meta(out_p, meta)
    return {"ok": True, "onnx": str(out_p), "bytes": out_p.stat().st_size, "opset": int(opset),
            "meta": str(out_p.with_name(out_p.name + ".meta.json")),
            "outputs": {"boxes": list(boxes.shape), "scores": list(scores.shape)}}


def quantize_onnx(model_onnx: str | Path, out_onnx: str | Path) -> dict[str, Any]:
    try:
        from onnxruntime.quantization import QuantType, quantize_dynamic
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"缺少 onnxruntime 量化组件: {exc}") from exc
    src = Path(model_onnx)
    dst = Path(out_onnx)
    dst.parent.mkdir(parents=True, exist_ok=True)
    quantize_dynamic(model_input=str(src), model_output=str(dst), weight_type=QuantType.QUInt8)
    meta = _load_meta(src)
    _write_meta(dst, meta)
    import numpy as np
    import onnxruntime as ort

    sess = ort.InferenceSession(str(dst), providers=["CPUExecutionProvider"])
    inp = sess.get_inputs()[0].name
    x = np.zeros((1, 3, int(meta["imgsz"]), int(meta["imgsz"])), dtype=np.float32)
    boxes, scores = sess.run(None, {inp: x})
    return {"ok": True, "onnx": str(dst), "bytes": dst.stat().st_size, "source_bytes": src.stat().st_size,
            "ratio": round(dst.stat().st_size / max(1, src.stat().st_size), 3),
            "outputs": {"boxes": list(boxes.shape), "scores": list(scores.shape)},
            "meta": str(dst.with_name(dst.name + ".meta.json"))}


def predict_image(model_path: str | Path, image_path: str | Path, *, conf: float = 0.3,
                  nms: float = 0.45) -> dict[str, Any]:
    import numpy as np
    from PIL import Image

    inf = _Inference(model_path)
    im = np.asarray(Image.open(image_path).convert("RGB"), dtype=np.uint8)
    bgr = im[:, :, ::-1].copy()
    objs = inf.predict_bgr(bgr, conf=conf, nms=nms)
    return {"ok": True, "model": str(model_path), "image": str(image_path), "imgsz": inf.imgsz,
            "names": inf.names, "conf": conf, "nms": nms, "count": len(objs), "objects": objs}


def eval_model(model_path: str | Path, dataset: str | Path, *, split: str = "val", conf: float = 0.3,
               nms: float = 0.45, iou_thr: float = 0.5) -> dict[str, Any]:
    yt = _yolo_tool_mod()
    inf = _Inference(model_path)
    res = yt.evaluate(dataset, split=split, conf=conf, nms=nms, iou_thr=iou_thr, detector=inf)
    res["model"] = str(model_path)
    return res


# ------------------------------------------------------------------ CLI
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="YOLO 风格轻量检测器训练/导出/量化/推理/评估（可选 extra [train]）")
    sub = p.add_subparsers(dest="cmd", required=True)
    tr = sub.add_parser("train", help="训练（输出 best.pt + train_report.json）")
    tr.add_argument("--dataset", required=True)
    tr.add_argument("--out", required=True)
    tr.add_argument("--epochs", type=int, default=20)
    tr.add_argument("--imgsz", type=int, default=64)
    tr.add_argument("--batch-size", type=int, default=4)
    tr.add_argument("--base-channels", type=int, default=16)
    tr.add_argument("--lr", type=float, default=3e-3)
    tr.add_argument("--seed", type=int, default=0)
    ex = sub.add_parser("export", help="导出 ONNX（opset 17）+ <onnx>.meta.json")
    ex.add_argument("--ckpt", required=True)
    ex.add_argument("--out", required=True)
    ex.add_argument("--opset", type=int, default=17)
    q = sub.add_parser("quantize", help="onnxruntime 动态 int8 量化")
    q.add_argument("--onnx", required=True)
    q.add_argument("--out", required=True)
    pr = sub.add_parser("predict", help="单图推理（.pt 或 .onnx）")
    pr.add_argument("--model", required=True)
    pr.add_argument("--image", required=True)
    pr.add_argument("--conf", type=float, default=0.3)
    pr.add_argument("--nms", type=float, default=0.45)
    ev = sub.add_parser("eval-model", help="在 YOLO 数据集上评估 mAP@0.5（复用 yolo_tool.evaluate）")
    ev.add_argument("--model", required=True)
    ev.add_argument("--dataset", required=True)
    ev.add_argument("--split", default="val")
    ev.add_argument("--conf", type=float, default=0.3)
    ev.add_argument("--nms", type=float, default=0.45)
    ev.add_argument("--iou-thr", type=float, default=0.5)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.cmd == "train":
            res = train_model(args.dataset, args.out, epochs=args.epochs, imgsz=args.imgsz,
                              batch_size=args.batch_size, base_channels=args.base_channels,
                              lr=args.lr, seed=args.seed,
                              log=lambda m: print(m, file=sys.stderr))
        elif args.cmd == "export":
            res = export_onnx(args.ckpt, args.out, opset=args.opset)
        elif args.cmd == "quantize":
            res = quantize_onnx(args.onnx, args.out)
        elif args.cmd == "predict":
            res = predict_image(args.model, args.image, conf=args.conf, nms=args.nms)
        elif args.cmd == "eval-model":
            res = eval_model(args.model, args.dataset, split=args.split, conf=args.conf,
                             nms=args.nms, iou_thr=args.iou_thr)
        else:
            return 2
    except RuntimeError as exc:
        print(f"✘ {exc}", file=sys.stderr)
        return 2
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
