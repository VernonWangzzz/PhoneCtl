#!/usr/bin/env python3
"""Electron 壳打包（macOS）：PyInstaller 边车 + Electron 运行时 → PhoneCtl.app → dmg。

结构（打包后）：
  PhoneCtl.app/Contents/MacOS/PhoneCtl            # Electron 主进程（main.js）
  PhoneCtl.app/Contents/Resources/app.asar        # main.js / preload.js / package.json
  PhoneCtl.app/Contents/Resources/bin/phonectl    # PyInstaller 边车（含 web/、runtime/js/、adb、ffmpeg、scrcpy-server、licenses）
  PhoneCtl.app/Contents/Resources/licenses/       # 第三方许可文本（同原生壳）
  PhoneCtl-<ver>.dmg（根目录含 README.txt + Applications 软链）

步骤：
  1. 边车：复用 --runtime-dir，或用 build_app.build_pyinstaller_runtime() 重新打（含内置二进制校验）
  2. 准备 electron 项目目录（package.json 版本号、图标、main.js/preload.js）
  3. electron-builder --mac dir（跳过签名，identity=null）→ PhoneCtl.app
  4. 拷 licenses → Resources/licenses/；codesign --force --deep --sign <identity>（默认 ad-hoc）
  5. 复用 build_app.build_dmg() 打 dmg（自动带 README.txt 首次打开说明 + Applications 软链）

用法：
  python3 packaging/desktop/build_electron.py --out dist --version 0.1.0
  python3 packaging/desktop/build_electron.py --out dist/releases/v0.1.0/_stage --version 0.1.0 --runtime-dir dist/_runtime/phonectl
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[2]


def _build_app_module():
    spec = importlib.util.spec_from_file_location("phonectl_build_app", Path(__file__).resolve().with_name("build_app.py"))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _prepare_agent_module():
    spec = importlib.util.spec_from_file_location("phonectl_prepare_agent",
                                                  Path(__file__).resolve().with_name("prepare_agent.py"))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def ensure_agent_runtime(repo: Path, *, allow_install: bool = True,
                         prepare_fn: Callable[[Path], Path] | None = None) -> Path | None:
    """返回打包用的 Agent 会话页运行时目录（含 node_modules/@deepseek-ai/dsh + phone-ctl 插件）。

    - 显式给了 prepare_fn → 直接用它（测试/定制）；
    - 仓库里有 packaging/desktop/prepare_agent.py（真实仓库）→ 缺/版本不符时 npm 安装（allow_install=False 则失败）；
    - 假仓库/测试目录没有该脚本 → 返回 None（不阻塞测试，也不产出 agent 资源）。
    """
    if prepare_fn is not None:
        return Path(prepare_fn(repo))
    if not (repo / "packaging" / "desktop" / "prepare_agent.py").is_file():
        return None
    pa = _prepare_agent_module()
    try:
        return Path(pa.prepare_agent(allow_install=allow_install)["dir"])
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"Agent 会话页运行时未就绪（先跑 packaging/desktop/prepare_agent.py）: {exc}") from exc


def electron_project_dir(repo: Path) -> Path:
    return repo / "packaging" / "desktop" / "electron"


def node_modules_ready(repo: Path) -> bool:
    nm = electron_project_dir(repo) / "node_modules"
    return (nm / ".bin" / "electron-builder").exists() and (nm / "electron" / "dist").is_dir()


def ensure_node_modules(repo: Path, *, allow_npm: bool = True, npm: str | None = None,
                        timeout: int = 1800, run: Callable[..., Any] = subprocess.run) -> dict[str, Any]:
    """确认 electron / electron-builder 已装（缺则 npm install，用项目里的 package.json 锁版本）。

    Windows：CreateProcess 不解析 `.cmd`，直接传 "npm" 会 FileNotFoundError；
    必须用 `shutil.which` 拿 `npm.cmd` 全路径（显式传入 `npm` 时原样使用）。
    """
    proj = electron_project_dir(repo)
    if node_modules_ready(repo):
        return {"installed": False, "ok": True, "dir": str(proj)}
    if not allow_npm:
        return {"installed": False, "ok": False, "error": f"缺少 {proj}/node_modules（先在该目录 npm install，或去掉 --no-npm）"}
    if npm is None:
        npm = shutil.which("npm") or ("npm.cmd" if sys.platform == "win32" else "npm")
    r = run([npm, "install", "--no-audit", "--no-fund"], cwd=str(proj), capture_output=True, text=True, timeout=timeout)
    ok = getattr(r, "returncode", 1) == 0
    out = ((getattr(r, "stdout", "") or "") + (getattr(r, "stderr", "") or "")).strip()[-600:]
    if ok and not node_modules_ready(repo):
        return {"installed": True, "ok": False, "error": f"npm install 完成但 node_modules 仍不完整: {out}"}
    return {"installed": True, "ok": ok, "error": "" if ok else f"npm install 失败: {out}"}


def stage_electron_project(stage: Path, repo: Path, version: str) -> Path:
    """把 electron 源码（main.js/preload.js/package.json + 图标 + 边车目录）摆成 electron-builder 能直接构建的目录。"""
    src = electron_project_dir(repo)
    app = stage / "app"
    app.mkdir(parents=True, exist_ok=True)
    for name in ("main.js", "preload.js"):
        shutil.copyfile(src / name, app / name)
    pkg = json.loads((src / "package.json").read_text(encoding="utf-8"))
    pkg["version"] = version
    (app / "package.json").write_text(json.dumps(pkg, ensure_ascii=False, indent=2), encoding="utf-8")
    for icon in ("AppIcon.icns", "AppIcon.ico", "AppIcon.png"):
        p = src.parent / icon
        if p.is_file():
            shutil.copyfile(p, app / icon)
    # extraResources: from "../sidecar" to "bin" → stage/sidecar
    if not (stage / "sidecar").is_dir():
        raise RuntimeError(f"缺少边车目录: {stage / 'sidecar'}（先构建 PyInstaller 运行时）")
    return app


def build_electron(out_dir: str | Path, *, repo: str | Path | None = None, version: str = "0.1.0",
                   runtime_dir: str | Path | None = None, sign_identity: str | None = "-",
                   keep_app: bool = False, make_dmg: bool = True, allow_npm: bool = True,
                   timeout: int = 1800, run: Callable[..., Any] = subprocess.run,
                   build_runtime: Callable[..., Path] | None = None,
                   allow_agent_install: bool = True,
                   prepare_agent_fn: Callable[[Path], Path] | None = None) -> dict[str, Any]:
    """完整构建：边车 → electron-builder dir → licenses → codesign → dmg。返回产物路径与步骤记录。"""
    repo_p = Path(repo or ROOT).resolve()
    out = Path(out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    stage = out / "_electron_stage"
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True, exist_ok=True)

    steps: list[dict[str, Any]] = []

    # 1) 边车（PyInstaller onedir）
    sidecar = stage / "sidecar"
    if runtime_dir is not None:
        rt = Path(runtime_dir).expanduser().resolve()
        if not (rt / "phonectl").exists() and not (rt / "phonectl.exe").exists():
            raise RuntimeError(f"runtime_dir 缺少可执行文件 phonectl: {rt}")
        shutil.copytree(rt, sidecar, symlinks=True)
        steps.append({"step": "sidecar", "mode": "reuse", "from": str(rt)})
    else:
        ba = _build_app_module()
        fn = build_runtime or ba.build_pyinstaller_runtime
        built = Path(fn(repo_p, stage / "_sidecar_build"))
        shutil.move(str(built), str(sidecar))
        shutil.rmtree(stage / "_sidecar_build", ignore_errors=True)
        steps.append({"step": "sidecar", "mode": "pyinstaller", "path": str(sidecar)})

    # 2) npm 依赖
    nm = ensure_node_modules(repo_p, allow_npm=allow_npm, run=run)
    steps.append({"step": "node_modules", **nm})
    if not nm.get("ok"):
        raise RuntimeError(f"Electron 依赖未就绪: {nm.get('error')}")

    # 2b) Agent 会话页运行时（DSH Web：@deepseek-ai/dsh + phone-ctl 客户端插件）→ Resources/agent/dsh
    agent_dir = ensure_agent_runtime(repo_p, allow_install=allow_agent_install,
                                     prepare_fn=prepare_agent_fn)
    if agent_dir is not None:
        steps.append({"step": "agent", "dir": str(agent_dir)})

    # 3) electron 项目目录（agent 不交给 electron-builder：它会全局排除 node_modules，见第 5 步自己拷）
    app_proj = stage_electron_project(stage, repo_p, version)

    # 4) electron-builder --mac dir（identity=null：签名自己做，ad-hoc 可控）
    eb = electron_project_dir(repo_p) / "node_modules" / ".bin" / "electron-builder"
    env = dict(os.environ)
    env["CSC_IDENTITY_AUTO_DISCOVERY"] = "false"
    cmd = [str(eb), "--mac", "dir", "--config.directories.output=out"]
    r = run(cmd, cwd=str(app_proj), env=env, capture_output=True, text=True, timeout=timeout)
    if getattr(r, "returncode", 1) != 0:
        tail = ((getattr(r, "stderr", "") or "") + (getattr(r, "stdout", "") or "")).strip()[-500:]
        raise RuntimeError(f"electron-builder 失败(rc={getattr(r, 'returncode', '?')}): {tail}")
    app_dir = next(iter(sorted((app_proj / "out").glob("mac-*/PhoneCtl.app"))), None)
    if app_dir is None or not app_dir.is_dir():
        raise RuntimeError(f"electron-builder 未产出 PhoneCtl.app（看 {app_proj / 'out'}）")
    steps.append({"step": "electron-builder", "app": str(app_dir)})

    # 5) licenses + 签名
    ba = _build_app_module()
    copied = ba.copy_licenses(app_dir / "Contents" / "Resources", repo_p)
    steps.append({"step": "licenses", "files": copied})
    if agent_dir is not None:
        # electron-builder 的 FileMatcher 对 extraResources 也套 !**/node_modules/**，dsh 的 node_modules 会被吞掉；
        # 所以 Agent 会话页运行时（DSH）在这个阶段直接拷进 Resources/agent（app 还没签名，不影响 codesign）。
        # 约定路径 Contents/Resources/agent/dsh（Electron 传 PHONECTL_DSH_DIR=resourcesPath/agent/dsh）
        dst_agent = app_dir / "Contents" / "Resources" / "agent" / "dsh"
        if dst_agent.exists():
            shutil.rmtree(dst_agent)
        dst_agent.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(Path(agent_dir), dst_agent, symlinks=True)
        steps.append({"step": "agent_copy", "to": str(dst_agent)})
    if sign_identity:
        sc = run(["codesign", "--force", "--deep", "--sign", str(sign_identity), str(app_dir)],
                 capture_output=True, text=True, timeout=300)
        if getattr(sc, "returncode", 1) != 0:
            raise RuntimeError(f"codesign 签名失败: {(getattr(sc, 'stderr', '') or '').strip()[:300]}")
        sv = run(["codesign", "--verify", "--deep", "--strict", str(app_dir)], capture_output=True, text=True, timeout=120)
        if getattr(sv, "returncode", 1) != 0:
            raise RuntimeError(f"codesign 校验失败: {(getattr(sv, 'stderr', '') or '').strip()[:300]}")
        steps.append({"step": "codesign", "identity": str(sign_identity)})
    else:
        steps.append({"step": "codesign", "identity": ""})

    # 6) dmg（复用原生壳的 build_dmg：README.txt + Applications 软链 + UDZO）
    dmg: Path | None = None
    if make_dmg:
        dmg = ba.build_dmg(app_dir, out, name="PhoneCtl", version=version)
        steps.append({"step": "dmg", "path": str(dmg)})
    kept: Path | None = None
    if keep_app:
        kept = out / "PhoneCtl.app"
        if kept.exists():
            shutil.rmtree(kept)
        shutil.copytree(app_dir, kept, symlinks=True)
        steps.append({"step": "keep_app", "path": str(kept)})
    return {"ok": True, "app": str(kept or app_dir), "dmg": str(dmg) if dmg else "", "stage": str(stage),
            "version": version, "steps": steps}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="构建 PhoneCtl Electron 壳（macOS：.app + .dmg）")
    ap.add_argument("--out", default="dist")
    ap.add_argument("--repo", default=str(ROOT))
    ap.add_argument("--version", default="0.1.0")
    ap.add_argument("--runtime-dir", default=None, help="复用已有 PyInstaller 运行时（里面有 phonectl）")
    ap.add_argument("--sign-identity", default="-", help='codesign 身份（默认 "-" ad-hoc；传 "" 跳过）')
    ap.add_argument("--keep-app", action="store_true", help="把 PhoneCtl.app 也拷到 --out")
    ap.add_argument("--no-dmg", action="store_true", help="只出 .app，不打 dmg")
    ap.add_argument("--no-npm", action="store_true", help="不自动 npm install（缺依赖直接失败）")
    a = ap.parse_args(argv)
    try:
        res = build_electron(a.out, repo=a.repo, version=a.version, runtime_dir=a.runtime_dir,
                             sign_identity=a.sign_identity or "", keep_app=a.keep_app,
                             make_dmg=not a.no_dmg, allow_npm=not a.no_npm)
    except Exception as exc:  # noqa: BLE001
        print(f"✘ {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(f"✔ app: {res['app']}")
    if res["dmg"]:
        p = Path(res["dmg"])
        print(f"✔ dmg: {p} ({p.stat().st_size if p.exists() else 0} bytes)")
    for s in res["steps"]:
        print(f"  · {s.get('step')}: " + ", ".join(f"{k}={v}" for k, v in s.items() if k != "step" and k != "files"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
