"""客户端状态快照（`GET /client/status` 与 `phonectl client status` 共用，避免两份口径）。"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

from phonectl import __version__, doctor, platforms


def update_status() -> dict[str, Any]:
    """离线 release manifest 的更新检查（`PHONECTL_UPDATE_MANIFEST` 未配置时只报 configured=false）。"""
    from phonectl import upgrade

    src = (os.environ.get("PHONECTL_UPDATE_MANIFEST") or "").strip()
    out: dict[str, Any] = {"available": False, "latest": "", "notes": "", "current": __version__,
                           "manifest_configured": bool(src), "artifact": None}
    if not src:
        return out
    try:
        chk = upgrade.check_update(upgrade.load_manifest(src))
        out.update(available=bool(chk.get("update_available")), latest=str(chk.get("latest") or ""),
                   notes=str(chk.get("notes") or ""), artifact=chk.get("artifact"))
    except Exception as exc:  # noqa: BLE001
        out["error"] = str(getattr(exc, "code", type(exc).__name__))
    return out


def token_configured(cfg: Any, token: str = "") -> bool:
    return bool(token) or bool(getattr(cfg, "token", "")) or (Path(cfg.data_root) / "token").is_file()


def build_status(cfg: Any, *, token: str = "", include_llm: bool = True) -> dict[str, Any]:
    """环境自检 + 更新 + LLM 设置（口径与 `/client/status` 一致）。"""
    from phonectl.ai.llm import llm_settings_public

    doc = doctor.collect_checks(cfg, vision_url=getattr(cfg, "vision_url", ""), probe_wda=True)
    out: dict[str, Any] = {
        "version": __version__,
        "platform": sys.platform,
        "frozen": platforms.is_frozen(),
        "data_root": str(cfg.data_root),
        "ok": doc["ok"],
        "checks": doc["checks"],
        "summary": doc["summary"],
        "token_configured": token_configured(cfg, token),
        "update": update_status(),
    }
    if include_llm:
        out["llm"] = llm_settings_public(cfg.data_root)
    return out
