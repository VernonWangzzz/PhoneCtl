"""远端视觉服务 OCR Perceiver：当 PHONECTL_VISION_URL 配置时替代 macOS Vision。"""
from __future__ import annotations

import base64
import difflib
from typing import Any

from phonectl.models import BBox, LocateResult, Observation
from phonectl.perceive.base import Perceiver


class RemoteOcrPerceiver(Perceiver):
    name = "ocr"

    def __init__(self, base_url: str, timeout: float = 15.0):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    @property
    def enabled(self) -> bool:
        return bool(self.base_url)

    def recognize(self, png_bytes: bytes) -> tuple[list[dict[str, Any]], int, int, str]:
        import httpx

        r = httpx.post(f"{self.base_url}/vision/ocr",
                       json={"image_b64": base64.b64encode(png_bytes).decode("ascii")},
                       timeout=self.timeout)
        r.raise_for_status()
        data = r.json() or {}
        return (list(data.get("blocks") or []), int(data.get("width") or 0),
                int(data.get("height") or 0), str(data.get("engine") or "remote"))

    def find(self, obs: Observation, shot: bytes | None, target: str, **kw: Any) -> LocateResult | None:
        if not shot:
            return None
        target = (target or "").strip()
        if not target:
            return None
        blocks, width, height, engine = self.recognize(shot)
        w = width or getattr(obs, "width", 0) or 1
        h = height or getattr(obs, "height", 0) or 1
        t_low = target.casefold()
        best: tuple[float, dict[str, Any]] | None = None
        for b in blocks:
            text = str(b.get("text") or "").strip()
            if not text:
                continue
            s_low = text.casefold()
            if text == target:
                score = 1.0
            elif s_low == t_low:
                score = 0.99
            elif t_low in s_low:
                score = 0.85 + 0.05 * min(1.0, len(target) / max(len(text), 1))
            else:
                ratio = difflib.SequenceMatcher(None, t_low, s_low).ratio()
                if ratio < 0.72:
                    continue
                score = 0.40 + 0.25 * ratio
            ocr_conf = float(b.get("confidence", 1.0))
            conf = score * (0.75 + 0.25 * ocr_conf)
            bb = b.get("bbox") or {}
            bx, by, bw, bh = (float(bb.get(k, 0.0)) for k in ("x", "y", "w", "h"))
            norm = BBox(
                x=max(0.0, min(1.0, bx / w)),
                y=max(0.0, min(1.0, by / h)),
                w=max(0.0, min(1.0, bw / w)),
                h=max(0.0, min(1.0, bh / h)),
            )
            item = {"text": text, "confidence": ocr_conf, "bbox": norm}
            if best is None or conf > best[0]:
                best = (conf, item)
        if best is None:
            return None
        conf, item = best
        return LocateResult(
            text=item["text"],
            bbox=item["bbox"],
            source="ocr",
            confidence=round(min(1.0, conf), 3),
            raw={"ocr_confidence": round(item["confidence"], 3), "engine": engine, "remote": True},
        )
