"""按配置装配感知降级链（CLI / 服务共用）。"""
from __future__ import annotations

import os

from phonectl.config import Config
from phonectl.perceive.chain import PerceiveChain
from phonectl.perceive.ocr import OcrPerceiver
from phonectl.perceive.ocr_remote import RemoteOcrPerceiver
from phonectl.perceive.template import TemplatePerceiver
from phonectl.perceive.tree import TreePerceiver
from phonectl.perceive.vlm import VlmPerceiver


def build_chain(cfg: Config) -> PerceiveChain:
    available = {
        "tree": lambda: TreePerceiver(),
        "ocr": lambda: RemoteOcrPerceiver(cfg.vision_url) if cfg.vision_url else OcrPerceiver(
            level=os.environ.get("PHONECTL_OCR_LEVEL", "accurate"),
        ),
        "template": lambda: TemplatePerceiver(cfg.templates_dir),
        "vlm": lambda: VlmPerceiver(enabled=cfg.vlm_enabled, max_calls=cfg.vlm_max_calls),
    }
    perceivers = []
    for name in cfg.perceive:
        factory = available.get(name)
        if factory is None:
            continue
        if name == "vlm" and not cfg.vlm_enabled:
            continue
        p = factory()
        if getattr(p, "enabled", True) is False:
            continue
        if name == "ocr" and os.environ.get("PHONECTL_OCR_PREWARM") in ("1", "true", "yes") and hasattr(p, "prewarm"):
            try:
                p.prewarm()
            except Exception:  # noqa: BLE001
                pass
        perceivers.append(p)
    # 开启 VLM 但 perceive 列表没写 vlm 时，自动追加为最后兜底（仍受 enabled/max_calls 约束）
    if cfg.vlm_enabled and "vlm" not in [p.name for p in perceivers]:
        perceivers.append(VlmPerceiver(enabled=True, max_calls=cfg.vlm_max_calls))
    return PerceiveChain(perceivers, min_conf=cfg.min_confidence)
