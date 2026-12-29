"""pymobiledevice3（iOS CoreDevice）调用解析：内置优先，冻结态经 `phonectl pmd3` 代理。

- 源码态：`[python, -m, pymobiledevice3, *args]`
- 冻结态（.app / exe）：`[phonectl, pmd3, --, *args]`（CLI 里用 runpy 跑 pymobiledevice3.__main__，
  因为冻结后 sys.executable 是 phonectl 本体，不能再 `-m`）
- 环境变量 `PHONECTL_PYMOBILEDEVICE3` 可显式指定可执行文件
"""
from __future__ import annotations

import os
import sys


def cmd(args: list[str]) -> list[str]:
    """构造调用 pymobiledevice3 CLI 的命令行。"""
    override = (os.environ.get("PHONECTL_PYMOBILEDEVICE3") or "").strip()
    if override:
        return [override, *args]
    if getattr(sys, "frozen", False):
        return [sys.executable, "pmd3", "--", *args]
    return [sys.executable, "-m", "pymobiledevice3", *args]


def available() -> bool:
    """pymobiledevice3 是否可用（导入成功即可；不要求 USB 上已插设备）。"""
    try:
        import pymobiledevice3  # type: ignore[import-not-found]  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


def version() -> str:
    try:
        import importlib.metadata as md

        return str(md.version("pymobiledevice3"))
    except Exception:  # noqa: BLE001
        return ""


def is_bundled() -> bool:
    """pymobiledevice3 是否来自随包运行时（冻结态 _MEIPASS 内）。"""
    meipass = getattr(sys, "_MEIPASS", None)
    if not meipass:
        return False
    try:
        import pymobiledevice3  # noqa: F401

        return str(meipass) in str(pymobiledevice3.__file__)
    except Exception:  # noqa: BLE001
        return False
