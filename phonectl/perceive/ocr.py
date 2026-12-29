"""OCR Perceiver：macOS Vision（离线、零额外依赖，pyobjc）。

其他平台/无 Vision 时自动禁用（find 返回 None，不影响降级链）。
"""
from __future__ import annotations

import difflib
import time
from typing import Any

from phonectl.models import BBox, LocateResult, Observation

try:  # macOS only
    import Quartz
    import Vision
    from Foundation import NSData

    _HAS_VISION = True
except Exception:  # noqa: BLE001
    _HAS_VISION = False


def _cgimage(png_bytes: bytes) -> Any:
    data = NSData.dataWithBytes_length_(png_bytes, len(png_bytes))
    src = Quartz.CGImageSourceCreateWithData(data, None)
    return Quartz.CGImageSourceCreateImageAtIndex(src, 0, None)


_WARMUP_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d494844520000001000000010080200000090916836"
    "0000000c4944415408d763f8ffff3f0005fe02fea735b1ea0000000049454e44ae426082"
)


def _recognize_once(image: Any, languages: tuple[str, ...], lvl: int) -> Any:
    """执行一次 VNRecognizeTextRequest；失败抛 RuntimeError（由 recognize 负责重试）。"""
    req = Vision.VNRecognizeTextRequest.alloc().init()
    req.setRecognitionLevel_(lvl)
    req.setRecognitionLanguages_(list(languages))
    handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(image, None)
    ok, err = handler.performRequests_error_([req], None)
    if not ok:
        raise RuntimeError(f"Vision OCR failed: {err}")
    return req


def recognize(
    png_bytes: bytes,
    languages: tuple[str, ...] = ("zh-Hans", "en-US"),
    *,
    level: str = "accurate",
) -> list[dict[str, Any]]:
    """返回 [{text, confidence, bbox}]，bbox 为左上原点归一化坐标。

    level: accurate（默认，高精度）或 fast（VNRequestTextRecognitionLevelFast，更快）。
    """
    if not _HAS_VISION:
        return []
    image = _cgimage(png_bytes)
    if image is None:
        return []
    lvl = Vision.VNRequestTextRecognitionLevelFast if str(level).lower() == "fast" else Vision.VNRequestTextRecognitionLevelAccurate
    # macOS Vision 在系统高负载/E5RT 资源紧张时 performRequests 偶发失败
    # （"Vision OCR failed: ... e5rt_execution_stream_operation_create_precompiled_compute_operation_with_options ..."），
    # 重试最多 3 次（0.15s/0.35s 退避）避免瞬时错误直接打断流程；仍失败则抛给调用方（PerceiveChain 会降级到下一级）
    last_exc: Exception | None = None
    req = None
    for attempt in range(3):
        try:
            req = _recognize_once(image, languages, lvl)
            break
        except RuntimeError as exc:
            last_exc = exc
            if attempt < 2:
                time.sleep(0.15 if attempt == 0 else 0.35)
    if req is None:
        raise last_exc or RuntimeError("Vision OCR failed: unknown")
    out: list[dict[str, Any]] = []
    for ob in req.results() or []:
        cands = ob.topCandidates_(1)
        if not cands:
            continue
        top = cands[0]
        r = ob.boundingBox()
        x, y = float(r.origin.x), float(r.origin.y)
        w, h = float(r.size.width), float(r.size.height)
        out.append(
            {
                "text": str(top.string()),
                "confidence": float(top.confidence()),
                "bbox": BBox(
                    x=max(0.0, min(1.0, x)),
                    y=max(0.0, min(1.0, 1.0 - (y + h))),
                    w=max(0.0, min(1.0, w)),
                    h=max(0.0, min(1.0, h)),
                ),
            }
        )
    return out


def prewarm(languages: tuple[str, ...] = ("zh-Hans", "en-US"), level: str = "accurate") -> dict[str, Any]:
    """预热 Vision OCR（加载模型/语言资源），降低首个真实请求的冷启动延迟。"""
    t0 = time.perf_counter()
    try:
        recognize(_WARMUP_PNG, languages, level=level)
        return {"ok": True, "ms": round((time.perf_counter() - t0) * 1000.0, 2)}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "ms": round((time.perf_counter() - t0) * 1000.0, 2)}


class OcrPerceiver:
    name = "ocr"

    def __init__(self, languages: tuple[str, ...] = ("zh-Hans", "en-US"), level: str = "accurate"):
        self.languages = languages
        self.level = level

    def prewarm(self) -> dict[str, Any]:
        return prewarm(self.languages, level=self.level)

    @property
    def enabled(self) -> bool:
        return _HAS_VISION

    def find(
        self, obs: Observation, shot: bytes | None, target: str, **kw: Any
    ) -> LocateResult | None:
        if not _HAS_VISION or not shot:
            return None
        target = (target or "").strip()
        if not target:
            return None
        t_low = target.casefold()
        best: tuple[float, dict[str, Any]] | None = None
        for item in recognize(shot, self.languages, level=self.level):
            s = item["text"].strip()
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
            conf = score * (0.75 + 0.25 * item["confidence"])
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
            raw={"ocr_confidence": round(item["confidence"], 3)},
        )
