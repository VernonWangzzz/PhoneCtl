"""主机侧图像找色/找图（host-js findColor/findMultiColor/findImage）。

与 Android ColorMatcher/vision.findImage 语义对齐：
- 颜色 "#RRGGBB"，容差按 RGB 通道最大绝对差 <= tolerance；
- ROI 数组 [x, y, w, h]（也支持 {"x","y","w","h"} 或 {"x1","y1","x2","y2"}），夹在图像范围内；
- find_color 返回行优先第一个命中像素；find_multi_color 第一点为锚点（dx/dy 相对锚点）；
- find_template 用 OpenCV TM_CCOEFF_NORMED（现有依赖 opencv-python-headless），纯色模板拒绝；
  返回结果与 services/vision find_image_arrays 同形（found/score/x/y/w/h/nx/ny/scale）。
"""
from __future__ import annotations

import base64
import time
from typing import Any

import numpy as np


def parse_color(color: str) -> tuple[int, int, int]:
    s = str(color or "").strip().lstrip("#")
    if len(s) != 6:
        raise ValueError(f"非法颜色（需 #RRGGBB）: {color!r}")
    try:
        v = int(s, 16)
    except ValueError as exc:
        raise ValueError(f"非法颜色（需 #RRGGBB）: {color!r}") from exc
    return ((v >> 16) & 0xFF, (v >> 8) & 0xFF, v & 0xFF)


def _hex(rgb: tuple[int, int, int]) -> str:
    return "#%02X%02X%02X" % rgb


def _parse_roi(roi: Any, w: int, h: int) -> tuple[int, int, int, int]:
    """返回 (x, y, w, h)，已夹在图像内。"""
    if roi is None:
        return 0, 0, w, h
    if isinstance(roi, dict):
        if "x1" in roi or "y1" in roi or "x2" in roi or "y2" in roi:
            x = int(roi.get("x1") or 0)
            y = int(roi.get("y1") or 0)
            rw = int(roi.get("x2") or w) - x
            rh = int(roi.get("y2") or h) - y
        else:
            x = int(roi.get("x") or 0)
            y = int(roi.get("y") or 0)
            rw = int(roi.get("w", roi.get("width", w - x)))
            rh = int(roi.get("h", roi.get("height", h - y)))
    elif isinstance(roi, (list, tuple)) and len(roi) >= 4:
        x, y, rw, rh = (int(roi[i]) for i in range(4))
    else:
        raise ValueError("roi 需为 [x,y,w,h] 或对象")
    x = max(0, min(x, w - 1)) if w > 0 else 0
    y = max(0, min(y, h - 1)) if h > 0 else 0
    rw = max(1, min(rw, w - x)) if w > x else 0
    rh = max(1, min(rh, h - y)) if h > y else 0
    return x, y, rw, rh


def _decode_rgb(png_bytes: bytes) -> np.ndarray:
    import cv2

    arr = cv2.imdecode(np.frombuffer(png_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
    if arr is None:
        raise ValueError("截图解码失败（需 png/jpeg）")
    rgb = cv2.cvtColor(arr, cv2.COLOR_BGR2RGB)
    return rgb


def _decode_b64_image(raw: str) -> np.ndarray:
    import cv2

    s = str(raw or "").strip()
    if s.startswith("data:"):
        s = s.split(",", 1)[1] if "," in s else ""
    if not s:
        raise ValueError("缺少模板 base64")
    try:
        data = base64.b64decode(s)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"模板 base64 非法: {type(exc).__name__}") from exc
    arr = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
    if arr is None or arr.size == 0:
        raise ValueError("模板解码失败（需 png/jpeg）")
    return arr


def find_color(png_bytes: bytes, color: str, tolerance: int = 12,
               roi: Any = None) -> dict[str, Any]:
    rgb = parse_color(color)
    img = _decode_rgb(png_bytes)
    H, W = img.shape[:2]
    ox, oy, rw, rh = _parse_roi(roi, W, H)
    t0 = time.monotonic()
    region = img[oy:oy + rh, ox:ox + rw].astype(np.int16)
    diff = np.abs(region - np.array(rgb, dtype=np.int16))
    mask = np.all(diff <= int(tolerance), axis=2)
    idx = np.argwhere(mask)
    if idx.size == 0:
        return {"found": False, "color": _hex(rgb), "tolerance": int(tolerance),
                "took_ms": int((time.monotonic() - t0) * 1000)}
    ay, ax = int(idx[0, 0]), int(idx[0, 1])
    X, Y = ox + ax, oy + ay
    return {"found": True, "x": X, "y": Y, "nx": round(X / W, 6), "ny": round(Y / H, 6),
            "width": W, "height": H, "color": _hex(rgb), "tolerance": int(tolerance),
            "took_ms": int((time.monotonic() - t0) * 1000)}


def find_multi_color(png_bytes: bytes, colors: list[dict[str, Any]], tolerance: int = 12,
                     roi: Any = None) -> dict[str, Any]:
    if not isinstance(colors, list) or not colors:
        raise ValueError("colors 需为非空数组")
    img = _decode_rgb(png_bytes)
    H, W = img.shape[:2]
    ox, oy, rw, rh = _parse_roi(roi, W, H)
    region = img[oy:oy + rh, ox:ox + rw].astype(np.int16)
    t0 = time.monotonic()
    pts: list[dict[str, Any]] = []
    for i, p in enumerate(colors):
        if not isinstance(p, dict) or not p.get("color"):
            raise ValueError(f"colors[{i}] 需为对象且含 color")
        rgb = parse_color(str(p["color"]))
        dx = int(p.get("dx", p.get("x", 0)))
        dy = int(p.get("dy", p.get("y", 0)))
        tol = int(p["tolerance"]) if p.get("tolerance") is not None else int(tolerance)
        pts.append({"dx": dx, "dy": dy, "rgb": rgb, "tol": tol})

    def mask_for(rgb: tuple[int, int, int], tol: int) -> np.ndarray:
        return np.all(np.abs(region - np.array(rgb, dtype=np.int16)) <= tol, axis=2)

    anchor = pts[0]
    mask0 = mask_for(anchor["rgb"], anchor["tol"])
    anchors = np.argwhere(mask0)
    if anchors.size == 0:
        return {"found": False, "points": len(pts), "took_ms": int((time.monotonic() - t0) * 1000)}
    if len(anchors) > 5000:
        anchors = anchors[:5000]
    valid = np.ones(len(anchors), dtype=bool)
    for p in pts[1:]:
        ys = anchors[:, 0] + p["dy"]
        xs = anchors[:, 1] + p["dx"]
        inside = (ys >= 0) & (ys < rh) & (xs >= 0) & (xs < rw)
        valid &= inside
        if not valid.any():
            break
        m = mask_for(p["rgb"], p["tol"])
        ok = np.zeros(len(anchors), dtype=bool)
        ok[inside] = m[ys[inside], xs[inside]]
        valid &= ok
    hit = int(np.argmax(valid)) if valid.any() else -1
    if hit < 0:
        return {"found": False, "points": len(pts), "took_ms": int((time.monotonic() - t0) * 1000)}
    ay, ax = int(anchors[hit, 0]), int(anchors[hit, 1])
    X, Y = ox + ax, oy + ay
    return {"found": True, "x": X, "y": Y, "nx": round(X / W, 6), "ny": round(Y / H, 6),
            "width": W, "height": H, "color": _hex(anchor["rgb"]), "points": len(pts),
            "tolerance": anchor["tol"], "took_ms": int((time.monotonic() - t0) * 1000)}


def find_template(png_bytes: bytes, template_b64: str, threshold: float = 0.8,
                  roi: Any = None) -> dict[str, Any]:
    import cv2

    img = cv2.imdecode(np.frombuffer(png_bytes, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
    if img is None:
        raise ValueError("截图解码失败（需 png/jpeg）")
    tpl = _decode_b64_image(template_b64)
    if tpl.size == 0 or tpl.shape[0] < 2 or tpl.shape[1] < 2:
        raise ValueError("模板过小")
    if float(tpl.std()) < 2.0:
        raise ValueError("模板缺少纹理（纯色/近似纯色无法匹配）")
    H, W = img.shape[:2]
    ox, oy, rw, rh = _parse_roi(roi, W, H)
    canvas = img[oy:oy + rh, ox:ox + rw]
    th, tw = tpl.shape[:2]
    t0 = time.monotonic()
    if tw > canvas.shape[1] or th > canvas.shape[0]:
        return {"found": False, "score": 0.0, "x": 0, "y": 0, "w": 0, "h": 0,
                "nx": 0.0, "ny": 0.0, "scale": 0.0, "took_ms": int((time.monotonic() - t0) * 1000),
                "reason": "模板尺寸大于图像或 ROI"}
    res = cv2.matchTemplate(canvas, tpl, cv2.TM_CCOEFF_NORMED)
    _, mx, _, loc = cv2.minMaxLoc(res)
    found = float(mx) >= float(threshold)
    X, Y = int(loc[0] + ox), int(loc[1] + oy)
    return {"found": bool(found), "score": round(float(mx), 4), "x": X, "y": Y, "w": int(tw), "h": int(th),
            "nx": round((X + tw / 2.0) / W, 6), "ny": round((Y + th / 2.0) / H, 6),
            "scale": 1.0, "took_ms": int((time.monotonic() - t0) * 1000)}
