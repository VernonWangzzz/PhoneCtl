"""找图 Perceiver：OpenCV matchTemplate 多尺度，模板放 templates/ 目录（png）。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import cv2
import numpy as np

from phonectl.models import BBox, LocateResult, Observation

SCALES = (0.8, 0.9, 1.0, 1.1, 1.25)


class TemplatePerceiver:
    name = "template"

    def __init__(self, templates_dir: Path | str = "templates", threshold: float = 0.6):
        self.templates_dir = Path(templates_dir)
        self.threshold = threshold

    def _load(self, target: str) -> np.ndarray | None:
        p = Path(target)
        if not p.is_absolute():
            p = self.templates_dir / target
        if not p.is_file():
            return None
        img = cv2.imread(str(p), cv2.IMREAD_GRAYSCALE)
        return img

    def find(
        self, obs: Observation, shot: bytes | None, target: str, **kw: Any
    ) -> LocateResult | None:
        if not shot or not target:
            return None
        tpl = self._load(target)
        if tpl is None or tpl.size == 0:
            return None
        arr = np.frombuffer(shot, dtype=np.uint8)
        screen = cv2.imdecode(arr, cv2.IMREAD_GRAYSCALE)
        if screen is None:
            return None
        sh, sw = screen.shape[:2]
        th, tw = tpl.shape[:2]
        if th > sh or tw > sw:
            return None
        best: tuple[float, float, float, int, int, int, int] | None = None
        for scale in SCALES:
            w = max(4, int(round(tw * scale)))
            h = max(4, int(round(th * scale)))
            if w > sw or h > sh:
                continue
            resized = cv2.resize(tpl, (w, h), interpolation=cv2.INTER_AREA)
            res = cv2.matchTemplate(screen, resized, cv2.TM_CCOEFF_NORMED)
            _, max_val, _, max_loc = cv2.minMaxLoc(res)
            if best is None or max_val > best[0]:
                best = (float(max_val), float(max_loc[0]), float(max_loc[1]), w, h, sw, sh)
        if best is None or best[0] < self.threshold:
            return None
        score, x, y, w, h, sw, sh = best
        bbox = BBox(
            x=max(0.0, min(1.0, x / sw)),
            y=max(0.0, min(1.0, y / sh)),
            w=max(0.0, min(1.0, w / sw)),
            h=max(0.0, min(1.0, h / sh)),
        )
        return LocateResult(
            text=target, bbox=bbox, source="template", confidence=round(score, 3),
            raw={"scale": round(w / tw, 3)},
        )
