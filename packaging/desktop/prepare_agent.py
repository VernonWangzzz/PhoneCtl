#!/usr/bin/env python3
"""打包版 Agent 会话页运行时（DSH Web）准备：npm 安装 @deepseek-ai/dsh + 装 phone-ctl 客户端插件。

产物：`packaging/desktop/agent/dsh/`（不入 git）。electron-builder 把它作为 extraResources 拷到
`PhoneCtl.app/Contents/Resources/agent/dsh`，边车 `phonectl agent-web` 用 `PHONECTL_DSH_DIR`
（或 `../agent/dsh` 回退）找到它；Node 24 用随包内置的 `third_party/bin/<plat>/node`。

用法：
  python3 packaging/desktop/prepare_agent.py            # 缺/版本不对才装（npm 约 30s，需联网）
  python3 packaging/desktop/prepare_agent.py --force    # 强制重装
  python3 packaging/desktop/prepare_agent.py --verify   # 只校验，不安装

裁剪（实测不影响 dsh web 启动）：
- `@deepseek-ai/libreoffice-kit-darwin-arm64`（160MB，文档预览/转换）、`sherpa-onnx-darwin-arm64`
  （33MB，语音输入）——phone-ctl patch 已禁用对应面板（ui-sidebar-documentpreview 等）；
- 所有 `*.map` source map。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
LOCK_PATH = HERE / "agent.lock.json"
AGENT_DIR = HERE / "agent" / "dsh"
PLUGIN_SRC = HERE / "agent" / "plugin" / "ui-phone-ctl"
PLUGIN_PKG = "@deepseek-ai/dsh-client-ui-phone-ctl"
PRUNE_DIRS = (
    "node_modules/@deepseek-ai/libreoffice-kit-darwin-arm64",
    "node_modules/sherpa-onnx-darwin-arm64",
)


def load_lock() -> dict:
    return json.loads(LOCK_PATH.read_text(encoding="utf-8"))


def dsh_bin(d: Path) -> Path:
    return d / "node_modules" / "@deepseek-ai" / "dsh" / "lib" / "bin.js"


def verify_agent_dir(d: Path | None = None, version: str | None = None) -> list[str]:
    """返回问题列表（空 = 齐备可用）。"""
    d = Path(d or AGENT_DIR)
    version = version or str(load_lock().get("dsh_version") or "")
    probs: list[str] = []
    if not dsh_bin(d).is_file():
        probs.append(f"缺少 dsh 入口 {dsh_bin(d)}")
    pkg_json = d / "node_modules" / "@deepseek-ai" / "dsh" / "package.json"
    try:
        got = json.loads(pkg_json.read_text(encoding="utf-8")).get("version")
        if version and got != version:
            probs.append(f"dsh 版本不符：装的是 {got}，锁文件要 {version}")
    except OSError:
        probs.append(f"缺少 {pkg_json}")
    if not (d / "node_modules" / PLUGIN_PKG / "lib" / "client.js").is_file():
        probs.append(f"缺少 phone-ctl 客户端插件 {PLUGIN_PKG}/lib/client.js")
    return probs


def _find_npm() -> tuple[str, dict]:
    """用满足 dsh engines 的 Node 24 的 npm（nvm 里那个），返回 (npm, env)。"""
    sys.path.insert(0, str(ROOT))
    from phonectl import agent_web  # noqa: PLC0415

    node = agent_web.find_node()
    bindir = str(Path(node).parent)
    env = dict(os.environ)
    env["PATH"] = bindir + os.pathsep + env.get("PATH", "")
    npm = Path(bindir) / "npm"
    if not npm.is_file():
        npm = Path(shutil.which("npm", path=env["PATH"]) or "npm")
    return str(npm), env


def _copy_plugin(d: Path) -> None:
    dst = d / "node_modules" / PLUGIN_PKG
    if dst.exists():
        shutil.rmtree(dst)
    (dst / "lib").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(PLUGIN_SRC / "package.json", dst / "package.json")
    for name in ("client.js", "index.js"):
        shutil.copyfile(PLUGIN_SRC / "lib" / name, dst / "lib" / name)


def _prune(d: Path) -> dict:
    removed: list[str] = []
    for rel in PRUNE_DIRS:
        p = d / rel
        if p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
            removed.append(rel)
    maps = 0
    for root, _dirs, files in os.walk(d):
        for f in files:
            if f.endswith(".map"):
                try:
                    (Path(root) / f).unlink()
                    maps += 1
                except OSError:
                    pass
    return {"dirs": removed, "maps": maps}


def prepare_agent(*, force: bool = False, d: Path | None = None,
                  allow_install: bool = True,
                  log: Callable[[str], None] | None = None) -> dict:
    """确保 `agent/dsh/` 可用（缺/版本不符才安装）。返回步骤结果 dict。"""
    d = Path(d or AGENT_DIR)
    lock = load_lock()
    version = str(lock.get("dsh_version") or "")
    say = log or (lambda m: None)
    probs = verify_agent_dir(d, version)
    if not probs and not force:
        return {"ok": True, "installed": False, "dir": str(d), "version": version}
    if not allow_install:
        raise RuntimeError("agent 运行时不完整且禁止安装: " + "; ".join(probs))
    npm, env = _find_npm()
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True, exist_ok=True)
    (d / "package.json").write_text(json.dumps(
        {"name": "phonectl-agent-runtime", "private": True, "version": "0.0.0"},
        indent=2), encoding="utf-8")
    say(f"… npm install @deepseek-ai/dsh@{version}（约 30s，742MB）")
    r = subprocess.run([npm, "install", "--no-audit", "--no-fund", "--loglevel=error",
                        f"@deepseek-ai/dsh@{version}"],
                       cwd=str(d), env=env, capture_output=True, text=True, timeout=1800)
    if r.returncode != 0:
        tail = ((r.stderr or "") + (r.stdout or "")).strip()[-800:]
        raise RuntimeError(f"npm install 失败(rc={r.returncode}): {tail}")
    _copy_plugin(d)
    pruned = _prune(d)
    (d / ".phonectl-agent.json").write_text(
        json.dumps({"dsh_version": version, "plugin": PLUGIN_PKG, "pruned": pruned}, indent=2),
        encoding="utf-8")
    probs = verify_agent_dir(d, version)
    if probs:
        raise RuntimeError("prepare_agent 校验失败: " + "; ".join(probs))
    say(f"✔ agent dsh 就绪: {d}（裁剪 {len(pruned['dirs'])} 个重包 / {pruned['maps']} 个 .map）")
    return {"ok": True, "installed": True, "dir": str(d), "version": version, "pruned": pruned}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="准备打包版 Agent 会话页（DSH Web）运行时")
    ap.add_argument("--force", action="store_true", help="强制重装（忽略已有）")
    ap.add_argument("--verify", action="store_true", help="只校验不安装")
    a = ap.parse_args(argv)
    if a.verify:
        probs = verify_agent_dir()
        if probs:
            print("✘ agent 运行时未就绪: " + "; ".join(probs), file=sys.stderr)
            return 1
        print(f"✔ agent 运行时就绪: {AGENT_DIR}")
        return 0
    res = prepare_agent(force=a.force, log=lambda m: print(m, flush=True))
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
