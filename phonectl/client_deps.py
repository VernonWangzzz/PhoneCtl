"""依赖安装引导（`phonectl client install-deps`）：只做 macOS + Homebrew，不 sudo、不静默。

- 缺 `brew`：打印官方下载地址并返回 2（不自己下载安装包）。
- 有 `brew`：默认只打印将执行的命令；传 `--yes` 才真的执行。
"""
from __future__ import annotations

import shutil
import subprocess
from typing import Any, Callable, Sequence

# 工具 → (brew 命令, 官方地址)
TOOLS: dict[str, dict[str, Any]] = {
    "adb": {"cmd": ["brew", "install", "--cask", "android-platform-tools"],
            "url": "https://developer.android.com/tools/releases/platform-tools",
            "label": "Android Platform-Tools (adb)"},
    "ffmpeg": {"cmd": ["brew", "install", "ffmpeg"],
               "url": "https://ffmpeg.org/download.html",
               "label": "ffmpeg"},
}

Runner = Callable[[Sequence[str]], Any]


def _run(cmd: Sequence[str], runner: Runner | None = None) -> Any:
    if runner is not None:
        return runner(cmd)
    return subprocess.run(list(cmd), capture_output=True, text=True, timeout=900)


def plan(targets: list[str] | None = None) -> list[dict[str, Any]]:
    names = [t.strip() for t in (targets or list(TOOLS)) if t.strip()]
    unknown = [n for n in names if n not in TOOLS]
    if unknown:
        raise ValueError(f"未知依赖: {', '.join(unknown)}（可选: {', '.join(TOOLS)}）")
    return [{"name": n, **TOOLS[n]} for n in names]


def install(targets: list[str] | None = None, *, yes: bool = False, runner: Runner | None = None,
            which: Callable[[str], str | None] = shutil.which, platform: str | None = None) -> dict[str, Any]:
    """返回 {ok, platform, brew, steps:[{name, cmd, ran, rc}], notes, urls}。"""
    import sys as _sys

    plat = platform or _sys.platform
    out: dict[str, Any] = {"ok": False, "platform": plat, "brew": "", "steps": [], "notes": [], "urls": []}
    if plat == "win32":
        # Windows 客户端已内置 adb/ffmpeg/node（见 packaging/desktop/bins.lock.json windows-x86_64）
        out["ok"] = True
        out["notes"].append("Windows 客户端已内置 adb/ffmpeg/node，无需 install-deps；"
                            "如内置缺失请从 release 包重新解压")
        return out
    if plat != "darwin":
        out["notes"].append("install-deps 目前只支持 macOS / Windows")
        return out
    try:
        steps = plan(targets)
    except ValueError as exc:
        out["notes"].append(str(exc))
        return out
    brew = which("brew") or ""
    out["brew"] = brew
    if not brew:
        out["notes"].append("未找到 Homebrew（brew）。请先安装 Homebrew，或用官方包手动安装以下工具：")
        out["urls"] = [{"name": s["name"], "label": s["label"], "url": s["url"]} for s in steps]
        return out
    all_ok = True
    for s in steps:
        cmd = list(s["cmd"])
        cmd[0] = brew
        entry = {"name": s["name"], "cmd": " ".join(cmd), "ran": False, "rc": None}
        if yes:
            try:
                r = _run(cmd, runner)
                entry["ran"] = True
                entry["rc"] = int(getattr(r, "returncode", 1))
            except Exception as exc:  # noqa: BLE001
                entry["ran"] = True
                entry["rc"] = 1
                entry["error"] = f"{type(exc).__name__}: {exc}"
            if entry["rc"] != 0:
                all_ok = False
        out["steps"].append(entry)
    out["ok"] = bool(all_ok)
    if not yes:
        out["notes"].append("未加 --yes：只打印命令，未执行任何安装")
    return out
