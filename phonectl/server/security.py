"""本地 token：默认 127.0.0.1 绑定；令牌文件 0600，可用 PHONECTL_TOKEN 覆盖。"""
from __future__ import annotations

import hmac
import os
import secrets
import stat
from pathlib import Path

from phonectl.config import Config


def ensure_token(cfg: Config) -> str:
    if cfg.token:
        return cfg.token
    path = cfg.data_root / "token"
    if path.exists():
        val = path.read_text(encoding="utf-8").strip()
        if val:
            return val
    val = secrets.token_urlsafe(24)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(val, encoding="utf-8")
    try:
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass
    return val


def token_ok(expected: str, supplied: str | None) -> bool:
    if not expected:
        return True
    return bool(supplied) and hmac.compare_digest(expected, supplied)
