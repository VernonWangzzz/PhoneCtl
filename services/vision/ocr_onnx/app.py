"""PP-OCRv5 ONNX 本地服务。

优先采用成熟开源：RapidOCR（Apache-2.0，封装 PP-OCRv5 ONNX 预处理/后处理）+ ONNX Runtime。
本文件只做 HTTP 契约与引擎适配，便于测试注入 FakeEngine；未安装 rapidocr 时 /ocr 返回 503（fail-closed）。
"""
from __future__ import annotations

import base64
import binascii
import io
import os
from typing import Any, Protocol

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field


class OCRBlock(BaseModel):
    text: str
    box: list[list[float]] = Field(default_factory=list)  # 4 点多边形 [[x,y],...]，像素
    confidence: float = Field(default=1.0, ge=0, le=1)


class OCRIn(BaseModel):
    image_b64: str | None = None
    image_url: str | None = None
    roi: list[float] | None = None  # [x, y, w, h] 像素；None=整图
    lang: str = "ch"


class OCRBackend(Protocol):
    name: str

    def recognize(self, image_bytes: bytes, *, lang: str = "ch", roi: list[float] | None = None) -> list[dict[str, Any]]: ...


class RapidOCRBackend:
    """RapidOCR 懒加载后端；未安装依赖时 available() == False。

    大图默认按最长边 1400 降采样（实测 1080x2340 整屏 OCR 从 ~440-800ms 降到 ~220-290ms，
    行召回不变；可用 PHONECTL_OCR_MAX_SIDE 覆盖，0 表示不降采样）。返回坐标会换算回原图。
    """

    name = "rapidocr"

    def __init__(self, max_side: int | None = None) -> None:
        self._engine: Any = None
        self._error: str | None = None
        if max_side is None:
            try:
                max_side = int(os.environ.get("PHONECTL_OCR_MAX_SIDE", "1400"))
            except ValueError:
                max_side = 1400
        self.max_side = max(0, int(max_side))

    def _engine_kind(self) -> str | None:
        try:
            import rapidocr  # type: ignore  # noqa: F401
            return "rapidocr"
        except Exception as exc:  # noqa: BLE001
            self._error = f"{type(exc).__name__}: {exc}"
        try:
            import rapidocr_onnxruntime  # type: ignore  # noqa: F401
            return "rapidocr_onnxruntime"
        except Exception as exc:  # noqa: BLE001
            self._error = f"{type(exc).__name__}: {exc}"
            return None

    def available(self) -> bool:
        return self._engine_kind() is not None

    def warmup(self) -> dict[str, Any]:
        """加载模型并跑一张空白图，消除首个请求的冷启动延迟。"""
        import time as _time

        t0 = _time.perf_counter()
        try:
            kind = self._engine_kind()
            if kind is None:
                return {"ok": False, "error": self._error or "engine_unavailable",
                        "ms": round((_time.perf_counter() - t0) * 1000.0, 2)}
            import numpy as np
            from PIL import Image as _Image

            dummy = np.asarray(_Image.new("RGB", (64, 64), "white"))
            if kind == "rapidocr":
                if self._engine is None:
                    from rapidocr import RapidOCR  # type: ignore

                    self._engine = RapidOCR()
                self._engine(dummy)
            else:
                if self._engine is None:
                    from rapidocr_onnxruntime import RapidOCR  # type: ignore

                    self._engine = RapidOCR()
                self._engine(dummy, use_det=True, use_cls=False, use_rec=True)
            return {"ok": True, "ms": round((_time.perf_counter() - t0) * 1000.0, 2)}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}",
                    "ms": round((_time.perf_counter() - t0) * 1000.0, 2)}

    def recognize(self, image_bytes: bytes, *, lang: str = "ch", roi: list[float] | None = None) -> list[dict[str, Any]]:
        kind = self._engine_kind()
        if kind is None:
            raise RuntimeError("未安装 rapidocr / rapidocr_onnxruntime")
        image, scale = _prepare_image(image_bytes, roi, max_side=self.max_side)
        ox, oy = (0, 0)
        if roi and len(roi) == 4:
            ox, oy = int(round(roi[0])), int(round(roi[1]))

        def _pt(p: Any) -> list[float]:
            return [float(p[0]) / scale + ox, float(p[1]) / scale + oy]

        out: list[dict[str, Any]] = []
        if kind == "rapidocr":
            if self._engine is None:
                from rapidocr import RapidOCR  # type: ignore

                self._engine = RapidOCR()
            result = self._engine(image)
            txts = getattr(result, "txts", None) or []
            scores = getattr(result, "scores", None) or []
            boxes = getattr(result, "boxes", None)
            boxes_list = list(boxes) if boxes is not None else []
            for i, text in enumerate(txts):
                pts = [_pt(p) for p in boxes_list[i]] if i < len(boxes_list) else []
                conf = float(scores[i]) if i < len(scores) else 1.0
                out.append({"text": str(text), "box": pts, "confidence": conf})
            return out
        # rapidocr_onnxruntime（旧接口）
        if self._engine is None:
            from rapidocr_onnxruntime import RapidOCR  # type: ignore

            self._engine = RapidOCR()
        result, _elapse = self._engine(image, use_det=True, use_cls=True, use_rec=True)
        for box, text, score in result or []:
            pts = [_pt(p) for p in box] if box is not None else []
            out.append({"text": text, "box": pts, "confidence": float(score)})
        return out


def _prepare_image(image_bytes: bytes, roi: list[float] | None, *, max_side: int = 0) -> tuple[Any, float]:
    from PIL import Image
    import numpy as np

    img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    if roi and len(roi) == 4:
        x, y, w, h = (int(round(v)) for v in roi)
        img = img.crop((x, y, x + w, y + h))
    scale = 1.0
    if max_side > 0 and max(img.size) > max_side:
        scale = max_side / float(max(img.size))
        img = img.resize((max(1, int(round(img.width * scale))), max(1, int(round(img.height * scale)))),
                         Image.Resampling.LANCZOS)
    return np.asarray(img), scale


def _decode_b64(data: str) -> bytes:
    if data.startswith("data:") and "," in data:
        data = data.split(",", 1)[1]
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError(f"image_b64 不是合法 base64: {exc}") from exc
    if not raw:
        raise ValueError("image_b64 为空")
    return raw


def create_app(engine: OCRBackend | None = None) -> FastAPI:
    import os as _os

    app = FastAPI(title="phone-ctl-vision-ocr", version="0.1.0")
    backend: OCRBackend = engine or RapidOCRBackend()
    app.state.engine = backend

    @app.on_event("startup")
    async def _startup_warmup() -> None:
        if _os.environ.get("PHONECTL_VISION_WARMUP") in ("1", "true", "yes") and hasattr(backend, "warmup"):
            try:
                app.state.warmup = backend.warmup()
            except Exception:  # noqa: BLE001
                pass

    @app.get("/health")
    async def health() -> dict[str, Any]:
        available = getattr(backend, "available", lambda: True)()
        return {"ok": True, "engine": getattr(backend, "name", "unknown"), "available": available}

    @app.post("/ocr")
    async def ocr(body: OCRIn) -> dict[str, Any]:
        if body.image_b64 is None and body.image_url is None:
            raise HTTPException(status_code=422, detail="需要 image_b64 或 image_url")
        if body.image_url is not None and body.image_b64 is None:
            raise HTTPException(status_code=501, detail="image_url 抓取将在 M20 支持；请先传 image_b64")
        try:
            raw = _decode_b64(body.image_b64 or "")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        available = getattr(backend, "available", lambda: True)()
        if not available:
            raise HTTPException(status_code=503, detail="OCR 引擎未就绪：pip install rapidocr-onnxruntime（M20 安装 PP-OCRv5 ONNX 模型）")
        try:
            raw_blocks = backend.recognize(raw, lang=body.lang, roi=body.roi)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=f"OCR 推理失败: {type(exc).__name__}: {exc}") from exc
        blocks = [OCRBlock.model_validate(b) for b in raw_blocks]
        return {"ok": True, "engine": getattr(backend, "name", "unknown"), "blocks": [b.model_dump() for b in blocks]}

    return app


app = create_app()
