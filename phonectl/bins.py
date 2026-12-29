"""内置二进制（adb / ffmpeg / scrcpy-server）解析：内置优先，其次 PATH。

打包后它们位于 `_MEIPASS/assets/bin/`（见 packaging/desktop/build_app.py 的 --add-data）。
`ensure_bundled_path()` 在 CLI 入口把该目录放到 PATH 最前，因此 `shutil.which("adb")`、
`adb="adb"` / `ffmpeg="ffmpeg"` 这些既有调用点无需改动即可命中内置版本。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from phonectl import platforms


def bundled_bin_dir() -> Path | None:
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        d = Path(meipass) / "assets" / "bin"
        if d.is_dir():
            return d
    return None


def ensure_bundled_path() -> None:
    """冻结模式：把包内二进制目录放到 PATH 最前（幂等）。"""
    d = bundled_bin_dir()
    if not d:
        return
    cur = os.environ.get("PATH", "")
    parts = cur.split(os.pathsep) if cur else []
    if str(d) not in parts:
        os.environ["PATH"] = str(d) + (os.pathsep + cur if cur else "")


def resolve(name: str) -> str | None:
    """内置优先 → PATH；Windows 自动补 .exe；`PHONECTL_ADB` / `PHONECTL_FFMPEG` 可显式覆盖。"""
    override = os.environ.get(f"PHONECTL_{name.upper()}")
    if override:
        p = Path(override).expanduser()
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
    exe = platforms.bin_name(name)
    d = bundled_bin_dir()
    if d:
        cand = d / exe
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    return shutil.which(name) or shutil.which(exe)


def is_bundled(path: str | None) -> bool:
    if not path:
        return False
    meipass = getattr(sys, "_MEIPASS", None)
    return bool(meipass) and str(meipass) in str(path)


def version_of(name: str, *, timeout: float = 5.0) -> str:
    """`adb version` / `ffmpeg -version` 首行（失败返回 ""）。"""
    path = resolve(name)
    if not path:
        return ""
    args = [path, "version"] if name == "adb" else [path, "-version"]
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except Exception:  # noqa: BLE001
        return ""
    for line in ((r.stdout or "") + "\n" + (r.stderr or "")).splitlines():
        if line.strip():
            return line.strip()[:120]
    return ""
