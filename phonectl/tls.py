"""可选内置 TLS（uvicorn SSL 参数）。

环境变量：
- `PHONECTL_TLS_CERT`：证书 PEM 路径（可含完整链）
- `PHONECTL_TLS_KEY`：私钥 PEM 路径

两者都未设置 → 返回 `{}`（明文 HTTP，默认）；只设一个或文件不存在 → 抛 `ValueError`（启动期 fail-fast）。
用法：`uvicorn.run(app, host=..., port=..., **tls_uvicorn_kwargs())`。
限制（如实）：仅 HTTPS 终止，不做自动重定向（HTTP→HTTPS 由反代或客户端使用 https URL）；
MCP 端口（`phonectl mcp`/streamable-http）未走该参数；证书轮换需重启进程。
"""
from __future__ import annotations

import os
from pathlib import Path

ENV_CERT = "PHONECTL_TLS_CERT"
ENV_KEY = "PHONECTL_TLS_KEY"


def tls_uvicorn_kwargs() -> dict[str, str]:
    """返回 uvicorn 的 ssl 参数；未配置返回空 dict；配置不完整/文件缺失抛 ValueError。"""
    cert = os.environ.get(ENV_CERT, "").strip()
    key = os.environ.get(ENV_KEY, "").strip()
    if not cert and not key:
        return {}
    if not cert or not key:
        raise ValueError(f"TLS 配置不完整：{ENV_CERT} 与 {ENV_KEY} 必须同时设置")
    out: dict[str, str] = {}
    for label, raw, target in ((ENV_CERT, cert, "ssl_certfile"), (ENV_KEY, key, "ssl_keyfile")):
        p = Path(raw).expanduser()
        if not p.is_file():
            raise ValueError(f"{label} 文件不存在: {p}")
        out[target] = str(p)
    return out


def tls_enabled() -> bool:
    return bool(tls_uvicorn_kwargs())
