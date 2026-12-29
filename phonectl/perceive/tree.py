"""无障碍树定位：label/name/value 精确 → 子串 → 模糊，返回归一化 bbox。"""
from __future__ import annotations

import difflib
from typing import Any

from phonectl.models import BBox, LocateResult, Observation


def _node_texts(node: dict[str, Any]) -> list[str]:
    out = []
    for k in ("label", "name", "value", "text", "texts"):
        v = node.get(k)
        if isinstance(v, str) and v.strip():
            out.append(v)
        elif isinstance(v, list):
            out.extend(str(x) for x in v if str(x).strip())
    return out


def _bbox_from_rect(rect: Any, width: int, height: int) -> BBox | None:
    if not isinstance(rect, (list, tuple)) or len(rect) != 4:
        if isinstance(rect, dict):
            rect = [rect.get("x"), rect.get("y"), rect.get("width", rect.get("w")), rect.get("height", rect.get("h"))]
        else:
            return None
    if any(v is None for v in rect):
        return None
    x, y, w, h = [float(v) for v in rect]
    if width <= 0 or height <= 0:
        return None
    bx = max(0.0, min(1.0, x / width))
    by = max(0.0, min(1.0, y / height))
    bw = max(0.0, min(1.0 - bx, w / width))
    bh = max(0.0, min(1.0 - by, h / height))
    return BBox(x=bx, y=by, w=bw, h=bh)


class TreePerceiver:
    name = "tree"

    def find(
        self, obs: Observation, shot: bytes | None, target: str, **kw: Any
    ) -> LocateResult | None:
        target = (target or "").strip()
        if not target or not obs.nodes:
            return None
        width = obs.width or 0
        height = obs.height or 0
        if width <= 0 or height <= 0:
            return None
        best: tuple[float, str, BBox, dict[str, Any]] | None = None
        t_low = target.casefold()
        for node in obs.nodes:
            if node.get("visible") is False or node.get("in_viewport") is False:
                continue
            bbox = _bbox_from_rect(node.get("rect"), width, height)
            if bbox is None:
                continue
            for text in _node_texts(node):
                s = text.strip()
                s_low = s.casefold()
                if s == target:
                    score = 1.0
                elif s_low == t_low:
                    score = 0.99
                elif t_low in s_low:
                    score = 0.85 + 0.05 * min(1.0, len(target) / max(len(s), 1))
                else:
                    ratio = difflib.SequenceMatcher(None, t_low, s_low).ratio()
                    if ratio < 0.72:
                        continue
                    score = 0.40 + 0.25 * ratio
                if best is None or score > best[0]:
                    best = (score, s, bbox, node)
        if best is None:
            return None
        score, text, bbox, node = best
        return LocateResult(
            text=text,
            bbox=bbox,
            source="tree",
            confidence=round(min(1.0, score), 3),
            raw={"type": node.get("type"), "rect": node.get("rect")},
        )
