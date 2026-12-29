#!/usr/bin/env python3
"""Electron 壳打包（Windows 绿色 zip）：PyInstaller 边车 + Electron 运行时 → PhoneCtl-<ver>-win-x64.zip。

**必须在 Windows 上运行**：PyInstaller 不能交叉编译 Windows 边车（需要 Windows 版 Python + `pip install .[desktop]`）。
结构与 macOS Electron 壳一致，只是目录布局是 Windows 绿色包：

  PhoneCtl-<ver>-win-x64/
    PhoneCtl.exe                 # Electron 主进程（main.js）
    resources/app.asar           # main.js / preload.js / package.json
    resources/bin/phonectl.exe   # PyInstaller 边车（web/、runtime/js/、assets/bin/{adb.exe,AdbWinApi.dll,AdbWinUsbApi.dll,ffmpeg.exe,node.exe,models/}, assets/scrcpy, licenses/）
    resources/bin/licenses/      # 第三方许可（copy_licenses 拷进 sidecar 目录，随 extraResources 进包）

步骤（与 build_electron.py 对称）：
  1. 边车：复用 --runtime-dir，或用 build_app.build_pyinstaller_runtime() 重新打（需先 fetch_bins --fetch --platform windows-x86_64）
  2. copy_licenses(sidecar, repo) → sidecar/licenses/（landing 到 resources/bin/licenses/）
  3. electron-builder --win zip --x64（identity 不签，未签名沿用 SmartScreen 说明）
  4. 从 out 目录收集 zip 拷到 --out

用法（Windows 上）：
  python packaging/desktop/fetch_bins.py --fetch --platform windows-x86_64
  python packaging/desktop/build_win.py --out dist/releases/v0.1.0 --version 0.1.0
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[2]


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().with_name(filename))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def electron_builder_cmd(repo_p: Path) -> str:
    """electron-builder 可执行入口（Windows 上是 .cmd 垫片；POSIX 是 .bin/electron-builder）。"""
    proj = repo_p / "packaging" / "desktop" / "electron"
    if sys.platform == "win32":
        cand = proj / "node_modules" / ".bin" / "electron-builder.cmd"
        return str(cand) if cand.exists() else "electron-builder.cmd"
    return str(proj / "node_modules" / ".bin" / "electron-builder")


def electron_builder_argv(repo_p: Path, *args: str) -> list[str]:
    """调用 electron-builder 的 argv：Windows 的 .cmd 必须经 `cmd /d /s /c` + list2cmdline。

    CreateProcess 不能直接执行 .cmd；整条命令由 list2cmdline 负责加引号。
    """
    eb = electron_builder_cmd(repo_p)
    if sys.platform == "win32":
        return ["cmd", "/d", "/s", "/c", subprocess.list2cmdline([eb, *args])]
    return [eb, *args]



WIN_REQUIRED_MEMBERS = (
    "PhoneCtl.exe",
    "README.txt",
    "resources/bin/phonectl.exe",
    "resources/bin/_internal/web/index.html",
    "resources/bin/_internal/runtime/js/host_bridge.js",
    "resources/bin/_internal/assets/bin/adb.exe",
    "resources/bin/_internal/assets/bin/AdbWinApi.dll",
    "resources/bin/_internal/assets/bin/AdbWinUsbApi.dll",
    "resources/bin/_internal/assets/bin/ffmpeg.exe",
    "resources/bin/_internal/assets/bin/node.exe",
    "resources/bin/_internal/assets/bin/models/yolox_tiny.onnx",
    "resources/bin/_internal/assets/scrcpy/scrcpy-server-v5.1",
    "resources/bin/_internal/iphone-use/server/iphone_use.py",
    "resources/bin/_internal/licenses/THIRD_PARTY_LICENSES.md",
)


def win_readme(version: str) -> str:
    """zip 根目录的 README.txt（首次打开 / SmartScreen / 支持范围 / 排障）。"""
    return f"""PhoneCtl {version}（Windows x64 绿色包）首次使用说明
================================================

1. 把整个 zip 解压到一个短路径目录，例如 C:\\PhoneCtl\\（路径过长可能触发 Windows MAX_PATH 限制）。
2. 双击 PhoneCtl.exe。Windows SmartScreen 可能提示「已保护你的电脑」：
   点「更多信息」→「仍要运行」（本版本未做代码签名；后续版本会签名）。
3. 启动后会自动起本机控制面（http://127.0.0.1:8840）并打开设备墙窗口。
   再双击一次：控制面已在运行会直接复用，不会重复启动。
4. 内置组件（不需要另装）：adb、ffmpeg（LGPL）、node、scrcpy-server、YOLOX 视觉模型。
   Android 手机需打开「USB 调试」并授权本机；中文输入需要 ADBKeyboard（设备墙有引导）。
5. 本版本支持：Android（adb / Agent APK / scrcpy 投屏）、Web 自动化（本机 Chrome CDP）、控制面/设备墙/流程/脚本/AI/MCP。
   本版本不支持：iPhone 自动化（Windows 版 iPhone 支持在后续版本提供）、PC 驱动（Windows UI 自动化）。
6. 数据目录：%LOCALAPPDATA%\\phone-ctl（token、AI 设置、日志 desktop-serve.log、数据库）。
7. 更新 / AI 设置：设备墙右上角「⋯」→「关于」/「AI 设置」。
8. 第三方许可：resources\\bin\\_internal\\licenses\\。
9. 命令行排障（在解压目录里执行）：
       resources\\bin\\phonectl.exe client status
       resources\\bin\\phonectl.exe client doctor
       resources\\bin\\phonectl.exe client logs
"""


def add_readme_to_zip(zip_path: str | Path, text: str) -> None:
    """向 zip 根目录追加/替换 README.txt（保留原有全部条目与内容）。幂等。"""
    zp = Path(zip_path)
    tmp = zp.with_suffix(zp.suffix + ".tmp")
    with zipfile.ZipFile(zp) as zin, zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            if info.filename.replace("\\", "/").lower() == "readme.txt":
                continue
            zout.writestr(info, zin.read(info.filename))
        zout.writestr("README.txt", text.encode("utf-8"))
    tmp.replace(zp)


def verify_zip_layout(zip_path: str | Path) -> list[str]:
    """检查 zip 成员（兼容带/不带顶层目录两种布局）。返回问题列表（空=齐全）。"""
    with zipfile.ZipFile(Path(zip_path)) as zf:
        names = {n.replace("\\", "/") for n in zf.namelist()}
    problems: list[str] = []
    for m in WIN_REQUIRED_MEMBERS:
        if not any(n == m or n.endswith("/" + m) for n in names):
            problems.append(f"缺少 {m}")
    return problems



def build_windows(out_dir: str | Path, *, repo: str | Path | None = None, version: str = "0.1.0",
                  runtime_dir: str | Path | None = None, allow_npm: bool = True, arch: str = "x64",
                  timeout: int = 1800, run: Callable[..., Any] = subprocess.run,
                  build_runtime: Callable[..., Path] | None = None) -> dict[str, Any]:
    """构建 Windows 绿色 zip。返回 {ok, zip, stage, version, steps}；失败抛 RuntimeError。"""
    repo_p = Path(repo or ROOT).resolve()
    out = Path(out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    stage = out / "_win_stage"
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True, exist_ok=True)
    steps: list[dict[str, Any]] = []
    ba = _load("phonectl_build_app", "build_app.py")
    be = _load("phonectl_build_electron", "build_electron.py")

    # 1) 边车
    sidecar = stage / "sidecar"
    if runtime_dir is not None:
        rt = Path(runtime_dir).expanduser().resolve()
        if not (rt / "phonectl.exe").exists() and not (rt / "phonectl").exists():
            raise RuntimeError(f"runtime_dir 缺少可执行文件 phonectl.exe: {rt}")
        shutil.copytree(rt, sidecar, symlinks=True)
        steps.append({"step": "sidecar", "mode": "reuse", "from": str(rt)})
    else:
        fn = build_runtime or ba.build_pyinstaller_runtime
        built = Path(fn(repo_p, stage / "_sidecar_build"))
        shutil.move(str(built), str(sidecar))
        shutil.rmtree(stage / "_sidecar_build", ignore_errors=True)
        steps.append({"step": "sidecar", "mode": "pyinstaller", "path": str(sidecar)})
    if not (sidecar / "phonectl.exe").exists() and not (sidecar / "phonectl").exists():
        raise RuntimeError(f"边车目录缺少 phonectl(.exe): {sidecar}")

    # 2) licenses → sidecar/licenses（extraResources → resources/bin/licenses）
    copied = ba.copy_licenses(sidecar, repo_p)
    steps.append({"step": "licenses", "files": copied})

    # 3) npm 依赖 + electron 项目
    nm = be.ensure_node_modules(repo_p, allow_npm=allow_npm, run=run)
    steps.append({"step": "node_modules", **nm})
    if not nm.get("ok"):
        raise RuntimeError(f"Electron 依赖未就绪: {nm.get('error')}")
    app_proj = be.stage_electron_project(stage, repo_p, version)

    # 4) electron-builder --win zip
    env = dict(os.environ)
    env["CSC_IDENTITY_AUTO_DISCOVERY"] = "false"
    cmd = electron_builder_argv(repo_p, "--win", "zip", f"--{arch}",
                                "--config.directories.output=out")
    r = run(cmd, cwd=str(app_proj), env=env, capture_output=True, text=True, timeout=timeout)
    if getattr(r, "returncode", 1) != 0:
        tail = ((getattr(r, "stderr", "") or "") + (getattr(r, "stdout", "") or "")).strip()[-500:]
        raise RuntimeError(f"electron-builder 失败(rc={getattr(r, 'returncode', '?')}): {tail}")
    outdir = app_proj / "out"
    zips = sorted(outdir.glob("*.zip"), key=lambda p: p.stat().st_mtime, reverse=True) if outdir.is_dir() else []
    if not zips:
        raise RuntimeError(f"electron-builder 未产出 zip（看 {outdir}）")
    zips.sort(key=lambda p: (0 if "win" in p.name.lower() else 1, -p.stat().st_mtime))
    built_zip = zips[0]
    steps.append({"step": "electron-builder", "zip": str(built_zip)})

    # 5) 拷到 --out
    final_zip = out / built_zip.name
    if final_zip.exists():
        final_zip.unlink()
    shutil.copyfile(built_zip, final_zip)
    steps.append({"step": "zip", "path": str(final_zip)})

    # 6) README.txt + 布局校验 + sha256
    add_readme_to_zip(final_zip, win_readme(version))
    problems = verify_zip_layout(final_zip)
    if problems:
        raise RuntimeError("zip 布局校验失败: " + "; ".join(problems))
    sha = hashlib.sha256(final_zip.read_bytes()).hexdigest()
    steps.append({"step": "verify", "ok": True, "sha256": sha})
    return {"ok": True, "zip": str(final_zip), "sha256": sha, "stage": str(stage),
            "version": version, "steps": steps}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="构建 PhoneCtl Electron 壳（Windows 绿色 zip；需在 Windows 上运行）")
    ap.add_argument("--out", default="dist")
    ap.add_argument("--repo", default=str(ROOT))
    ap.add_argument("--version", default="0.1.0")
    ap.add_argument("--runtime-dir", default=None, help="复用已有 Windows PyInstaller 运行时（里面有 phonectl.exe）")
    ap.add_argument("--arch", default="x64", choices=["x64", "arm64"])
    ap.add_argument("--no-npm", action="store_true", help="不自动 npm install")
    a = ap.parse_args(argv)
    try:
        res = build_windows(a.out, repo=a.repo, version=a.version, runtime_dir=a.runtime_dir,
                            allow_npm=not a.no_npm, arch=a.arch)
    except Exception as exc:  # noqa: BLE001
        print(f"✘ {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(f"✔ zip: {res['zip']} ({Path(res['zip']).stat().st_size if Path(res['zip']).exists() else 0} bytes)")
    for s in res["steps"]:
        print(f"  · {s.get('step')}: " + ", ".join(f"{k}={v}" for k, v in s.items() if k not in ("step", "files")))
    print(json.dumps({"ok": True, "zip": res["zip"], "sha256": res.get("sha256", ""),
                      "version": res["version"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
