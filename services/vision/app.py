"""phone-ctl 统一视觉服务（M20）：OCR（RapidOCR/PP-OCR）、多尺度找图、找色/多点找色、检测（YOLOX ONNX）。

启动：`.venv/bin/python -m services.vision.app` → 默认 127.0.0.1:8850（env `PHONECTL_VISION_PORT`）。
端点（与主控制面分离，可独立部署）：
  GET  /health
  POST /vision/ocr         {image_b64, roi?: [x,y,w,h], lang?} → {blocks:[{text,box,confidence,bbox}],count,took_ms}
  POST /vision/find_image  {image_b64, template_b64, threshold?=0.8, scales?, roi?} → {found,score,x,y,w,h,nx,ny,scale,took_ms}
  POST /vision/find_color  {image_b64, color? | colors?: [{dx,dy,color,tolerance?}], tolerance?=12, roi?} → {found,x,y,nx,ny,...}
  POST /vision/detect      YOLOX/PP-YOLOE ONNX（模型未配置返回 503，fail-closed）
"""
from __future__ import annotations

import base64
import binascii
import io
import os
import time
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from services.vision.ocr_onnx.app import RapidOCRBackend
from services.vision.yolo_onnx import YoloxOnnxDetector


class OCRIn(BaseModel):
    image_b64: str
    roi: list[float] | None = None  # [x, y, w, h] 像素
    lang: str = "ch"


class FindImageIn(BaseModel):
    image_b64: str
    template_b64: str
    threshold: float = Field(default=0.8, ge=0.0, le=1.0)
    scales: list[float] = Field(default_factory=lambda: [0.8, 0.9, 1.0, 1.1, 1.25])
    roi: list[float] | None = None


class ColorPoint(BaseModel):
    dx: int = 0
    dy: int = 0
    color: str
    tolerance: int = Field(default=12, ge=0, le=255)


class FindColorIn(BaseModel):
    image_b64: str
    color: str | None = None
    colors: list[ColorPoint] | None = None  # 多点找色（首点为锚点）
    tolerance: int = Field(default=12, ge=0, le=255)
    roi: list[float] | None = None


class DetectIn(BaseModel):
    image_b64: str
    model: str | None = None
    threshold: float = Field(default=0.3, ge=0.0, le=1.0)


def _decode_b64(data: str) -> bytes:
    if not data:
        raise ValueError("image_b64 为空")
    if data.startswith("data:") and "," in data:
        data = data.split(",", 1)[1]
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError(f"base64 非法: {exc}") from exc
    if not raw:
        raise ValueError("数据为空")
    return raw


def _hex_to_rgb(color: str) -> tuple[int, int, int]:
    c = color.strip().lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    if len(c) != 6:
        raise ValueError(f"颜色格式非法（需 #RRGGBB）: {color}")
    try:
        return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)
    except ValueError as exc:
        raise ValueError(f"颜色格式非法: {color}") from exc


def _rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    return "#{:02X}{:02X}{:02X}".format(*[int(v) for v in rgb])


def _clamp_roi(roi: list[float] | None, w: int, h: int) -> tuple[int, int, int, int]:
    if not roi:
        return 0, 0, w, h
    x, y, rw, rh = (int(round(v)) for v in roi[:4])
    x = max(0, min(x, w - 1))
    y = max(0, min(y, h - 1))
    rw = max(1, min(rw, w - x))
    rh = max(1, min(rh, h - y))
    return x, y, rw, rh


def find_image_arrays(img: Any, tpl: Any, *, threshold: float = 0.8,
                      scales: list[float] | None = None, roi: list[float] | None = None) -> dict[str, Any]:
    """多尺度模板匹配（OpenCV TM_CCOEFF_NORMED）；img/tpl 为 BGR ndarray。"""
    import cv2
    import numpy as np

    if img is None or tpl is None:
        raise ValueError("图像或模板解码失败")
    H, W = img.shape[:2]
    ox, oy, rw, rh = _clamp_roi(roi, W, H)
    canvas = img[oy:oy + rh, ox:ox + rw]
    gray_tpl = cv2.cvtColor(tpl, cv2.COLOR_BGR2GRAY) if tpl.ndim == 3 else tpl
    if float(gray_tpl.std()) < 2.0:
        raise ValueError("模板缺少纹理（纯色/近似纯色无法匹配）")
    best: dict[str, Any] | None = None
    for s in (scales or [1.0]):
        s = float(s)
        if s <= 0:
            continue
        tw = max(1, int(round(tpl.shape[1] * s)))
        th = max(1, int(round(tpl.shape[0] * s)))
        if tw > canvas.shape[1] or th > canvas.shape[0] or tw < 2 or th < 2:
            continue
        resized = tpl if (tw, th) == (tpl.shape[1], tpl.shape[0]) else cv2.resize(tpl, (tw, th), interpolation=cv2.INTER_AREA)
        res = cv2.matchTemplate(canvas, resized, cv2.TM_CCOEFF_NORMED)
        _, mx, _, loc = cv2.minMaxLoc(res)
        if best is None or mx > best["score"]:
            best = {"score": float(mx), "x": int(loc[0] + ox), "y": int(loc[1] + oy), "w": tw, "h": th, "scale": s}
    if best is None:
        return {"found": False, "score": 0.0, "x": 0, "y": 0, "w": 0, "h": 0, "nx": 0.0, "ny": 0.0,
                "scale": 0.0, "reason": "模板尺寸大于图像或缩放后不可用"}
    found = best["score"] >= threshold
    best["found"] = bool(found)
    best["score"] = round(best["score"], 4)
    best["nx"] = round((best["x"] + best["w"] / 2.0) / W, 4)
    best["ny"] = round((best["y"] + best["h"] / 2.0) / H, 4)
    return best


def find_color_array(img_rgb: Any, *, color: str | None = None, colors: list[dict[str, Any]] | None = None,
                     tolerance: int = 12, roi: list[float] | None = None) -> dict[str, Any]:
    """RGB ndarray 找色（单点/多点）。返回像素坐标 + 归一化中心坐标（0..1）。"""
    import numpy as np

    if img_rgb is None:
        raise ValueError("图像解码失败")
    H, W = img_rgb.shape[:2]
    ox, oy, rw, rh = _clamp_roi(roi, W, H)
    region = img_rgb[oy:oy + rh, ox:ox + rw].astype(np.int16)

    def mask_for(rgb: tuple[int, int, int], tol: int) -> Any:
        diff = np.abs(region - np.array(rgb, dtype=np.int16))
        return np.all(diff <= int(tol), axis=2)

    if colors:
        pts = list(colors)
        anchor = pts[0]
        anchor_rgb = _hex_to_rgb(anchor["color"])
        tol = int(anchor.get("tolerance", tolerance))
        mask0 = mask_for(anchor_rgb, tol)
        anchors = np.argwhere(mask0)
        if anchors.size == 0:
            return {"found": False, "checked": 0, "points": len(pts)}
        # 按行优先取前 5000 个锚点候选
        if len(anchors) > 5000:
            anchors = anchors[:5000]
        valid = np.ones(len(anchors), dtype=bool)
        masks: dict[int, Any] = {}
        for idx, p in enumerate(pts[1:], start=1):
            rgb = _hex_to_rgb(p["color"])
            tol_i = int(p.get("tolerance", tolerance))
            masks[idx] = mask_for(rgb, tol_i)
        for idx, p in enumerate(pts[1:], start=1):
            ys = anchors[:, 0] + int(p.get("dy", 0))
            xs = anchors[:, 1] + int(p.get("dx", 0))
            inside = (ys >= 0) & (ys < rh) & (xs >= 0) & (xs < rw)
            valid &= inside
            if not valid.any():
                break
            m = masks[idx]
            ok_pix = np.zeros(len(anchors), dtype=bool)
            ok_pix[inside] = m[ys[inside], xs[inside]]
            valid &= ok_pix
        hit = int(np.argmax(valid)) if valid.any() else -1
        if hit < 0:
            return {"found": False, "checked": int(len(anchors)), "points": len(pts)}
        ay, ax = int(anchors[hit, 0]), int(anchors[hit, 1])
        X, Y = ox + ax, oy + ay
        return {"found": True, "x": X, "y": Y, "nx": round((X + 0.5) / W, 4), "ny": round((Y + 0.5) / H, 4),
                "color": _rgb_to_hex(anchor_rgb), "points": len(pts), "tolerance": tol,
                "checked": int(len(anchors))}

    if not color:
        raise ValueError("需要 color 或 colors")
    rgb = _hex_to_rgb(color)
    mask = mask_for(rgb, tolerance)
    idx = np.argwhere(mask)
    if idx.size == 0:
        return {"found": False, "color": _rgb_to_hex(rgb), "tolerance": tolerance}
    ay, ax = int(idx[0, 0]), int(idx[0, 1])
    X, Y = ox + ax, oy + ay
    return {"found": True, "x": X, "y": Y, "nx": round((X + 0.5) / W, 4), "ny": round((Y + 0.5) / H, 4),
            "color": _rgb_to_hex(rgb), "tolerance": tolerance}


def create_app(ocr_backend: Any | None = None, detector: Any | None = None) -> FastAPI:
    import os as _os

    app = FastAPI(title="phone-ctl-vision", version="0.3.0")
    from phonectl.metrics import install_metrics

    install_metrics(app, "vision", "0.3.0")
    ocr = ocr_backend or RapidOCRBackend()
    app.state.ocr = ocr
    det = detector if detector is not None else YoloxOnnxDetector()
    app.state.detector = det

    @app.on_event("startup")
    async def _startup_warmup() -> None:
        if _os.environ.get("PHONECTL_VISION_WARMUP") in ("1", "true", "yes") and hasattr(ocr, "warmup"):
            try:
                app.state.warmup = ocr.warmup()
            except Exception:  # noqa: BLE001
                pass

    @app.get("/health")
    async def health() -> dict[str, Any]:
        ocr_ok = bool(getattr(ocr, "available", lambda: True)())
        det_ok = bool(getattr(det, "available", lambda: False)())
        return {
            "ok": True,
            "ocr": {"engine": getattr(ocr, "name", "unknown"), "available": ocr_ok},
            "detect": {"engine": "yolox-onnx", "available": det_ok,
                       "model": getattr(det, "model_path", "") or None},
            "find_image": True, "find_color": True,
        }

    @app.post("/vision/ocr")
    async def vision_ocr(body: OCRIn) -> dict[str, Any]:
        try:
            raw = _decode_b64(body.image_b64)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not bool(getattr(ocr, "available", lambda: True)()):
            raise HTTPException(status_code=503, detail="OCR 引擎未就绪：pip install rapidocr onnxruntime")
        t0 = time.monotonic()
        try:
            raw_blocks = ocr.recognize(raw, lang=body.lang, roi=body.roi)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=f"OCR 推理失败: {type(exc).__name__}: {exc}") from exc
        width = height = 0
        try:
            from PIL import Image

            with Image.open(io.BytesIO(raw)) as im:
                width, height = im.size
        except Exception:  # noqa: BLE001
            pass
        blocks = []
        for b in raw_blocks:
            box = b.get("box") or []
            if box:
                xs = [float(p[0]) for p in box]
                ys = [float(p[1]) for p in box]
                bbox = {"x": round(min(xs), 1), "y": round(min(ys), 1),
                        "w": round(max(xs) - min(xs), 1), "h": round(max(ys) - min(ys), 1)}
            else:
                bbox = {"x": 0, "y": 0, "w": 0, "h": 0}
            blocks.append({"text": str(b.get("text", "")), "box": box,
                           "confidence": round(float(b.get("confidence", 1.0)), 4), "bbox": bbox})
        return {"ok": True, "engine": getattr(ocr, "name", "unknown"), "blocks": blocks,
                "count": len(blocks), "width": width, "height": height,
                "took_ms": int((time.monotonic() - t0) * 1000)}

    @app.post("/vision/find_image")
    async def vision_find_image(body: FindImageIn) -> dict[str, Any]:
        import cv2
        import numpy as np

        try:
            img_raw = _decode_b64(body.image_b64)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        try:
            tpl_raw = _decode_b64(body.template_b64)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"模板 base64 非法: {exc}") from exc
        img = cv2.imdecode(np.frombuffer(img_raw, np.uint8), cv2.IMREAD_COLOR)
        tpl = cv2.imdecode(np.frombuffer(tpl_raw, np.uint8), cv2.IMREAD_COLOR)
        t0 = time.monotonic()
        try:
            out = find_image_arrays(img, tpl, threshold=body.threshold, scales=body.scales, roi=body.roi)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        out["took_ms"] = int((time.monotonic() - t0) * 1000)
        return out

    @app.post("/vision/find_color")
    async def vision_find_color(body: FindColorIn) -> dict[str, Any]:
        import cv2
        import numpy as np

        try:
            raw = _decode_b64(body.image_b64)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        bgr = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
        if bgr is None:
            raise HTTPException(status_code=400, detail="图像解码失败")
        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        t0 = time.monotonic()
        try:
            out = find_color_array(rgb, color=body.color,
                                   colors=[c.model_dump() for c in body.colors] if body.colors else None,
                                   tolerance=body.tolerance, roi=body.roi)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        out["took_ms"] = int((time.monotonic() - t0) * 1000)
        return out

    @app.post("/vision/detect")
    async def vision_detect(body: DetectIn) -> dict[str, Any]:
        if not bool(getattr(det, "available", lambda: False)()):
            raise HTTPException(status_code=503, detail="检测模型未配置：设置 PHONECTL_YOLO_MODEL=~/.cache/phonectl/yolox_tiny.onnx（先运行 services/vision/download_models.py）")
        import cv2
        import numpy as np

        try:
            raw = _decode_b64(body.image_b64)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        bgr = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
        if bgr is None:
            raise HTTPException(status_code=400, detail="图像解码失败")
        t0 = time.monotonic()
        try:
            out = det.detect(bgr, threshold=body.threshold)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=f"检测推理失败: {type(exc).__name__}: {exc}") from exc
        out["ok"] = True
        out["engine"] = "yolox-onnx"
        out["model"] = os.path.basename(getattr(det, "model_path", "") or "")
        out["took_ms_wall"] = int((time.monotonic() - t0) * 1000)
        return out

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    host = os.environ.get("PHONECTL_VISION_HOST", "127.0.0.1")
    port = int(os.environ.get("PHONECTL_VISION_PORT", "8850"))
    from phonectl.tls import tls_uvicorn_kwargs

    uvicorn.run(app, host=host, port=port, log_level="info", **tls_uvicorn_kwargs())
