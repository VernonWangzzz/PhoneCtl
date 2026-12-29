"""内置视觉服务（RapidOCR + YOLOX ONNX）：冻结态由 `phonectl serve` 在本进程线程里自启。

- 默认在 `127.0.0.1:8850` 起 `services.vision.app`（与独立部署同一个 app）；
- 只有「显式配置了 PHONECTL_VISION_URL」或 `PHONECTL_EMBED_VISION=0` 时不自启；
- 源码态默认不自启（`PHONECTL_EMBED_VISION=1` 可强制启用，方便测试/本地验证）；
- 自启成功后把 `PHONECTL_VISION_URL` 设成内置地址，后续 PerceiveChain / doctor 都走它；
- YOLOX 模型默认取随包 `assets/bin/models/yolox_tiny.onnx`（`PHONECTL_YOLO_MODEL` 可覆盖）。
"""
from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

DEFAULT_PORT = 8850
_server: Any = None
_url: str = ""
_lock = threading.Lock()


def _truthy(v: str | None) -> bool:
    return str(v or "").strip().lower() in ("1", "true", "yes", "on")


def bundled_model_path() -> str:
    """随包 YOLOX 模型路径（不存在返回空）。"""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        p = Path(meipass) / "assets" / "bin" / "models" / "yolox_tiny.onnx"
        if p.is_file():
            return str(p)
    return ""


def should_embed(cfg: Any = None) -> tuple[bool, str]:
    """是否应启用内置视觉服务；返回 (启用?, 原因)。"""
    explicit_url = (getattr(cfg, "vision_url", "") or os.environ.get("PHONECTL_VISION_URL") or "").strip()
    if explicit_url:
        return False, f"已配置外部视觉服务 {explicit_url}"
    flag = os.environ.get("PHONECTL_EMBED_VISION")
    if flag is not None and flag.strip() != "":
        if not _truthy(flag):
            return False, "PHONECTL_EMBED_VISION=0"
        return True, "PHONECTL_EMBED_VISION=1"
    if getattr(sys, "frozen", False):
        return True, "打包运行时内置"
    return False, "源码模式未显式启用（PHONECTL_EMBED_VISION=1 可启用）"


def vision_port() -> int:
    try:
        return int(os.environ.get("PHONECTL_VISION_PORT_EMBED") or os.environ.get("PHONECTL_VISION_PORT", DEFAULT_PORT))
    except ValueError:
        return DEFAULT_PORT


def maybe_start(cfg: Any = None) -> dict[str, Any]:
    """在 serve 进程内线程启动内置视觉服务（幂等）。返回 {started, url, reason}。"""
    global _server, _url
    if _url and (os.environ.get("PHONECTL_VISION_URL") or "").strip() == _url:
        # 幂等：自己起的服务已在跑（cfg/env 已被改成内置地址）
        if cfg is not None and not getattr(cfg, "vision_url", ""):
            cfg.vision_url = _url
        elif cfg is not None:
            cfg.vision_url = _url
        return {"started": True, "url": _url, "reason": "已启动"}
    ok, reason = should_embed(cfg)
    if not ok:
        return {"started": False, "url": (getattr(cfg, "vision_url", "") or ""), "reason": reason}
    with _lock:
        if _url:
            if cfg is not None:
                cfg.vision_url = _url
            return {"started": True, "url": _url, "reason": "已启动"}
        port = vision_port()
        host = os.environ.get("PHONECTL_VISION_HOST", "127.0.0.1")
        # 模型：环境变量 > 随包模型
        if not (os.environ.get("PHONECTL_YOLO_MODEL") or "").strip():
            mp = bundled_model_path()
            if mp:
                os.environ["PHONECTL_YOLO_MODEL"] = mp
        try:
            import uvicorn

            from services.vision.app import create_app

            app = create_app()
            config = uvicorn.Config(app, host=host, port=port, log_level="warning", access_log=False)
            server = uvicorn.Server(config)
            t = threading.Thread(target=server.run, name="embedded-vision", daemon=True)
            t.start()
            # 等端口就绪（最多 ~8s；onnxruntime/rapidocr 是懒加载，不会拖慢启动）
            import socket

            deadline = time.time() + 8.0
            while time.time() < deadline:
                with socket.socket() as s:
                    s.settimeout(0.3)
                    if s.connect_ex((host, port)) == 0:
                        break
                time.sleep(0.1)
            _server = server
            _url = f"http://{host}:{port}"
            os.environ["PHONECTL_VISION_URL"] = _url
            if cfg is not None:
                cfg.vision_url = _url
            return {"started": True, "url": _url, "reason": reason}
        except Exception as exc:  # noqa: BLE001
            return {"started": False, "url": "", "reason": f"启动失败: {type(exc).__name__}: {exc}"}


def reset_for_tests() -> None:
    global _server, _url
    _server = None
    _url = ""
