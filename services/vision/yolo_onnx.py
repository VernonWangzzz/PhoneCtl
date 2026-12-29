"""YOLOX ONNX 目标检测（Apache-2.0 YOLOX 模型；COCO 80 类；无 Ultralytics 依赖）。

模型输入 [1,3,H,W] float32 0..255（letterbox 114 灰边）；输出 [1,N,85] 未解码
(cx,cy,w,h,obj,*80cls)；按官方 demo_postprocess 解码 + 逐类 NMS。
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np

COCO_NAMES = [
    "person", "bicycle", "car", "motorcycle", "airplane", "bus", "train", "truck", "boat",
    "traffic light", "fire hydrant", "stop sign", "parking meter", "bench", "bird", "cat", "dog",
    "horse", "sheep", "cow", "elephant", "bear", "zebra", "giraffe", "backpack", "umbrella",
    "handbag", "tie", "suitcase", "frisbee", "skis", "snowboard", "sports ball", "kite",
    "baseball bat", "baseball glove", "skateboard", "surfboard", "tennis racket", "bottle",
    "wine glass", "cup", "fork", "knife", "spoon", "bowl", "banana", "apple", "sandwich", "orange",
    "broccoli", "carrot", "hot dog", "pizza", "donut", "cake", "chair", "couch", "potted plant",
    "bed", "dining table", "toilet", "tv", "laptop", "mouse", "remote", "keyboard", "cell phone",
    "microwave", "oven", "toaster", "sink", "refrigerator", "book", "clock", "vase", "scissors",
    "teddy bear", "hair drier", "toothbrush",
]
assert len(COCO_NAMES) == 80


def letterbox(img: Any, input_hw: tuple[int, int]) -> tuple[Any, float]:
    """BGR HWC uint8 → 等比缩放 + 114 灰边填充，返回 (CHW float32 [1,3,H,W], ratio)。"""
    import cv2

    h, w = img.shape[:2]
    ih, iw = input_hw
    ratio = min(ih / h, iw / w)
    nh, nw = max(1, int(round(h * ratio))), max(1, int(round(w * ratio)))
    resized = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_LINEAR)
    canvas = np.full((ih, iw, 3), 114, dtype=np.uint8)
    canvas[:nh, :nw] = resized
    chw = np.ascontiguousarray(canvas.transpose(2, 0, 1)).astype(np.float32)[None]
    return chw, ratio


def decode_yolox(outputs: Any, input_hw: tuple[int, int]) -> Any:
    """把 YOLOX 原始输出 [1,N,85] 解码为 [1,N,85]，坐标/尺寸为输入图（letterbox 后）像素。"""
    out = np.array(outputs, dtype=np.float32, copy=True)
    if out.ndim == 2:
        out = out[None, ...]
    ih, iw = input_hw
    grids: list[Any] = []
    strides: list[Any] = []
    for stride in (8, 16, 32):
        hs, ws = ih // stride, iw // stride
        xv, yv = np.meshgrid(np.arange(ws), np.arange(hs))
        grid = np.stack((xv, yv), 2).reshape(1, -1, 2)
        grids.append(grid)
        strides.append(np.full((1, grid.shape[1], 1), stride, dtype=np.float32))
    grid_all = np.concatenate(grids, 1).astype(np.float32)
    stride_all = np.concatenate(strides, 1).astype(np.float32)
    if out.shape[1] != grid_all.shape[1]:
        # 自定义尺寸/模型时按输出长度截断或报错
        if grid_all.shape[1] < out.shape[1]:
            raise ValueError(f"模型输出 anchor 数 {out.shape[1]} 与输入尺寸网格 {grid_all.shape[1]} 不匹配")
        out = out[:, :grid_all.shape[1], :]
    out[..., :2] = (out[..., :2] + grid_all) * stride_all
    out[..., 2:4] = np.exp(np.clip(out[..., 2:4], -20, 20)) * stride_all
    return out


class YoloxOnnxDetector:
    def __init__(self, model_path: str | None = None, labels: list[str] | None = None,
                 providers: list[str] | None = None):
        self.model_path = model_path if model_path is not None else os.environ.get("PHONECTL_YOLO_MODEL", "")
        self.labels = list(labels) if labels else list(COCO_NAMES)
        self.providers = providers
        self._sess: Any = None
        self._lock = threading.Lock()
        self._input_name: str = ""
        self._input_hw: tuple[int, int] = (416, 416)
        self._error: str | None = None

    def available(self) -> bool:
        p = (self.model_path or "").strip()
        return bool(p) and Path(p).expanduser().is_file()

    def _session(self) -> Any:
        if self._sess is not None:
            return self._sess
        with self._lock:
            if self._sess is not None:
                return self._sess
            import onnxruntime as ort

            path = str(Path(self.model_path).expanduser())
            self._sess = ort.InferenceSession(path, providers=self.providers or ["CPUExecutionProvider"])
            inp = self._sess.get_inputs()[0]
            self._input_name = inp.name
            shape = inp.shape
            h = int(shape[2]) if len(shape) >= 4 and isinstance(shape[2], int) else 416
            w = int(shape[3]) if len(shape) >= 4 and isinstance(shape[3], int) else 416
            self._input_hw = (h, w)
            return self._sess

    def detect(self, img_bgr: Any, *, threshold: float = 0.3, nms: float = 0.45) -> dict[str, Any]:
        import cv2

        sess = self._session()
        t0 = time.monotonic()
        H, W = img_bgr.shape[:2]
        inp, ratio = letterbox(img_bgr, self._input_hw)
        raw = sess.run(None, {self._input_name: inp})[0]
        pred = decode_yolox(raw, self._input_hw)[0]
        if pred.shape[1] != 5 + len(self.labels):
            raise ValueError(f"模型输出类别数 {pred.shape[1] - 5} 与标签数 {len(self.labels)} 不一致")
        obj = pred[:, 4]
        cls_scores = pred[:, 5:]
        cls_ids = cls_scores.argmax(1)
        conf = obj * cls_scores[np.arange(len(obj)), cls_ids]
        keep = conf >= float(threshold)
        if not np.any(keep):
            return {"objects": [], "count": 0, "took_ms": int((time.monotonic() - t0) * 1000),
                    "input_hw": list(self._input_hw)}
        boxes = pred[keep, :4]
        confs = conf[keep]
        cls_keep = cls_ids[keep]
        cx, cy, bw, bh = boxes[:, 0], boxes[:, 1], boxes[:, 2], boxes[:, 3]
        x1 = (cx - bw / 2) / ratio
        y1 = (cy - bh / 2) / ratio
        x2 = (cx + bw / 2) / ratio
        y2 = (cy + bh / 2) / ratio
        x1 = np.clip(x1, 0, W)
        y1 = np.clip(y1, 0, H)
        x2 = np.clip(x2, 0, W)
        y2 = np.clip(y2, 0, H)
        final: list[dict[str, Any]] = []
        for cid in np.unique(cls_keep):
            idx = np.where(cls_keep == cid)[0]
            rects = [[float(x1[i]), float(y1[i]), float(x2[i] - x1[i]), float(y2[i] - y1[i])] for i in idx]
            scores = [float(confs[i]) for i in idx]
            chosen = cv2.dnn.NMSBoxes(rects, scores, 0.0, float(nms))
            for j in (chosen.flatten() if len(chosen) else []):
                i = int(idx[int(j)])
                bx1, by1, bx2, by2 = float(x1[i]), float(y1[i]), float(x2[i]), float(y2[i])
                w_box, h_box = bx2 - bx1, by2 - by1
                if w_box <= 1 or h_box <= 1:
                    continue
                label = self.labels[int(cid)] if int(cid) < len(self.labels) else str(int(cid))
                final.append({
                    "label": label, "class_id": int(cid), "score": round(float(confs[i]), 4),
                    "box": [round(bx1, 1), round(by1, 1), round(bx2, 1), round(by2, 1)],
                    "x": round(bx1, 1), "y": round(by1, 1),
                    "w": round(w_box, 1), "h": round(h_box, 1),
                    "nx": round((bx1 + w_box / 2) / W, 4), "ny": round((by1 + h_box / 2) / H, 4),
                })
        final.sort(key=lambda o: -o["score"])
        return {"objects": final, "count": len(final), "took_ms": int((time.monotonic() - t0) * 1000),
                "input_hw": list(self._input_hw)}
