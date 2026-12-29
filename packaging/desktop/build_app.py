#!/usr/bin/env python3
"""macOS 桌面安装包构建（M23 商业化）：生成 phone-ctl.app（可选 .dmg）。

产物结构：
  PhoneCtl.app/Contents/Info.plist
  PhoneCtl.app/Contents/MacOS/phone-ctl-launcher   # shell 启动器（双击启动控制面并打开设备墙）
双击无参数行为：若 8840 健康已运行 → 直接打开浏览器；否则运行 `phonectl setup --non-interactive` 初始化
（幂等，仅首次生成 token/目录），后台启动 `phonectl serve`，等健康后 `open http://127.0.0.1:8840`。
终端传参（如 `.../phone-ctl-launcher devices`）则透传给 `python -m phonectl`。

用法：
  python3 packaging/desktop/build_app.py --out dist --dmg
  open dist/PhoneCtl.app
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import platform
import plistlib
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]


def bin_platform() -> str:
    """二进制资产平台键，如 darwin-arm64 / windows-x86_64（与 packaging/desktop/bins.lock.json 对齐）。"""
    mach = (platform.machine() or "").lower()
    arch = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "x86_64", "amd64": "x86_64"}.get(mach, mach)
    sysname = {"darwin": "darwin", "win32": "windows", "linux": "linux"}.get(sys.platform, sys.platform)
    return f"{sysname}-{arch}"


def bundle_data_args(repo_p: Path, *, bin_plat: str | None = None, sep: str | None = None) -> list[str]:
    """PyInstaller --add-data 参数：web/、runtime/js/ 必带；内置二进制/许可/ scrcpy 存在才带。

    冻结后这些资源落在 `_MEIPASS/<dest>`：`phonectl/server/app.py` 的 `WEB_DIR=parents[2]/web` 与
    `phonectl/js_host.py` 的 `parents[1]/runtime/js` 正好命中。
    `bin_plat` 可指定资产平台（如 windows-x86_64），`sep` 默认 `os.pathsep`（Windows `;` / POSIX `:`）。
    """
    sep = os.pathsep if sep is None else sep  # Windows 是 ";"，POSIX 是 ":"
    bin_plat = bin_plat or bin_platform()
    pairs: list[tuple[Path, str]] = [
        (repo_p / "web", "web"),
        (repo_p / "runtime" / "js", "runtime/js"),
    ]
    bin_dir = repo_p / "third_party" / "bin" / bin_plat
    if bin_dir.is_dir():
        pairs.append((bin_dir, "assets/bin"))
    scrcpy_dir = repo_p / "third_party" / "scrcpy"
    if scrcpy_dir.is_dir():
        pairs.append((scrcpy_dir, "assets/scrcpy"))
    for name in ("profiles", "templates", "third_party/iphone-use"):
        d = repo_p / Path(name)
        if d.is_dir():
            pairs.append((d, Path(name).name))
    lic = repo_p / "THIRD_PARTY_LICENSES.md"
    if lic.is_file():
        # PyInstaller 的 --add-data 目标是目录：单文件也放目录里 → _internal/licenses/THIRD_PARTY_LICENSES.md
        pairs.append((lic, "licenses"))
    args: list[str] = []
    for src, dest in pairs:
        args += ["--add-data", f"{src}{sep}{dest}"]
    return args


def collect_data_args(packages: list[str]) -> list[str]:
    """PyInstaller `--collect-data <pkg>`：只对已安装的包追加（包内资源文件，如 pykdebugparser/trace.codes）。"""
    import importlib.util

    out: list[str] = []
    for pkg in packages:
        try:
            if importlib.util.find_spec(pkg) is not None:
                out += ["--collect-data", pkg]
        except Exception:  # noqa: BLE001
            continue
    return out


def copy_metadata_args() -> list[str]:
    """PyInstaller `--copy-metadata <dist>`：把已装发行版的 *.dist-info 带进包。

    冻结后 `importlib.metadata.version(...)` 需要它们（pymobiledevice3 的 apple_compress 等依赖会查元数据，
    缺了会 `No package metadata was found for ...`）。打包环境里所有已装 dist 都带上，体量很小。
    """
    try:
        import importlib.metadata as md
    except Exception:  # noqa: BLE001
        return []
    names: set[str] = set()
    for d in md.distributions():
        try:
            n = (d.metadata.get("Name") or "").strip()
        except Exception:  # noqa: BLE001
            n = ""
        if n:
            names.add(n)
    args: list[str] = []
    for n in sorted(names):
        args += ["--copy-metadata", n]
    return args


def verify_bins(repo_p: Path) -> list[str]:
    """校验内置二进制是否齐备（调 packaging/desktop/fetch_bins.py）；返回问题列表（空=齐）。"""
    import importlib.util

    fb = repo_p / "packaging" / "desktop" / "fetch_bins.py"
    if not fb.is_file():
        return []
    spec = importlib.util.spec_from_file_location("phonectl_fetch_bins", fb)
    if spec is None or spec.loader is None:
        return [f"无法加载 {fb}"]
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return list(mod.verify(repo_p, bin_platform()))


def launcher_script(repo: Path) -> str:
    repo_q = shlex.quote(str(repo))
    return f'''#!/bin/bash
# phone-ctl 桌面启动器（由 packaging/desktop/build_app.py 生成）
set -u
REPO="${{PHONECTL_HOME:-{repo_q}}}"
PY="$REPO/.venv/bin/python"
if [ ! -x "$PY" ]; then
  PY="$(command -v python3 || true)"
fi
if [ -z "$PY" ]; then
  echo "未找到 Python 3：请安装 Python 3.10+ 或保留仓库 .venv" >&2
  exit 1
fi
export PYTHONPATH="$REPO${{PYTHONPATH:+:$PYTHONPATH}}"
URL="http://127.0.0.1:8840"
if [ "$#" -gt 0 ]; then
  exec "$PY" -m phonectl "$@"
fi
if curl -s -m 1 "$URL/health" >/dev/null 2>&1; then
  open "$URL"
  exit 0
fi
LOG_DIR="$HOME/Library/Application Support/phone-ctl"
mkdir -p "$LOG_DIR" 2>/dev/null || true
"$PY" -m phonectl setup --non-interactive >"$LOG_DIR/desktop-setup.log" 2>&1 || true
nohup "$PY" -m phonectl serve >"$LOG_DIR/desktop-serve.log" 2>&1 &
for _ in $(seq 1 40); do
  if curl -s -m 1 "$URL/health" >/dev/null 2>&1; then
    open "$URL"
    exit 0
  fi
  sleep 0.5
done
echo "控制面启动超时，请查看 $LOG_DIR/desktop-serve.log" >&2
exit 1
'''


def standalone_launcher_script() -> str:
    """独立运行时启动器：逻辑在 Python 侧（`phonectl client launch`），shell 只负责找 runtime 并 exec。"""
    return '''#!/bin/bash
# phone-ctl 桌面启动器（standalone：内置 Python 运行时）
set -u
APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
RUNTIME="${PHONECTL_RUNTIME:-$APP_DIR/Resources/runtime}"
BIN="$RUNTIME/phonectl"
if [ ! -x "$BIN" ]; then
  echo "缺少内置运行时：$BIN（请用 packaging/desktop/build_app.py --standalone 重新构建）" >&2
  exit 1
fi
if [ "$#" -gt 0 ]; then
  exec "$BIN" "$@"
fi
exec "$BIN" client launch
'''



CORE_DEVICE_DATA_PKGS = ("pymobiledevice3", "pykdebugparser", "developer_disk_image", "ipsw_parser",
                         "pyimg4", "bpylist2", "opack2", "apple_symbols", "apple_compress",
                         "pyiosbackup", "pmd_pytcp", "pytun", "ioregistry", "bytestruct")


def coredevice_args(has_pmd3: bool | None = None) -> list[str]:
    """PyInstaller 的 iPhone CoreDevice 参数（pymobiledevice3 收集）。

    未安装 pymobiledevice3（如 Windows 构建环境）时整组跳过并显式 exclude，
    避免 `--collect-submodules` 对不存在的包报错；已安装时与原来完全一致。
    """
    if has_pmd3 is None:
        try:
            has_pmd3 = importlib.util.find_spec("pymobiledevice3") is not None
        except Exception:  # noqa: BLE001
            has_pmd3 = False
    if not has_pmd3:
        return ["--exclude-module", "pymobiledevice3"]
    return ["--hidden-import", "pymobiledevice3.__main__", "--collect-submodules", "pymobiledevice3",
            *collect_data_args(list(CORE_DEVICE_DATA_PKGS))]


def build_pyinstaller_runtime(repo: str | Path, out_dir: str | Path, *,
                              pyinstaller: str | None = None, timeout: int = 900) -> Path:
    """用 PyInstaller 生成独立 Python 运行时（onedir），返回含 `phonectl` 可执行文件的目录。"""
    import subprocess

    repo_p = Path(repo).resolve()
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    tool = pyinstaller or ""
    for cand in (repo_p / ".venv" / "bin" / "pyinstaller", repo_p / ".venv" / "Scripts" / "pyinstaller.exe"):
        if not tool and cand.exists():
            tool = str(cand)
    if not Path(tool).exists():
        tool = shutil.which("pyinstaller") or ""
    if not tool:
        raise RuntimeError("缺少 pyinstaller：先执行 .venv/bin/pip install pyinstaller")
    entry = repo_p / "packaging" / "desktop" / "entry.py"
    if not entry.is_file():
        raise RuntimeError(f"缺少入口脚本: {entry}")
    work = out / "_build"
    spec = out / "_spec"
    cmd = [tool, "--noconfirm", "--clean", "--onedir", "--name", "phonectl",
           "--paths", str(repo_p), "--distpath", str(out), "--workpath", str(work), "--specpath", str(spec),
           "--collect-all", "uvicorn", "--collect-all", "apscheduler", "--collect-all", "websockets",
           "--collect-all", "sse_starlette", "--collect-all", "starlette",
           "--hidden-import", "mcp.server.mcpserver",
           *(["--hidden-import", "Vision", "--hidden-import", "Quartz", "--hidden-import", "Foundation"]
             if sys.platform == "darwin" else []),
           "--hidden-import", "PIL.Image", "--hidden-import", "PIL.ImageDraw", "--hidden-import", "PIL.ImageFont",
           # 排除只是开发/训练用的重依赖（rapidocr/onnxruntime 的收集会顺带把 torch 拉进来，459MB）
           "--exclude-module", "torch", "--exclude-module", "torchvision", "--exclude-module", "torchaudio",
           "--exclude-module", "onnx", "--exclude-module", "jedi", "--exclude-module", "IPython",
           "--exclude-module", "psycopg", "--exclude-module", "psycopg_binary", "--exclude-module", "matplotlib",
           # iPhone CoreDevice（pymobiledevice3，typer CLI；`phonectl pmd3` 代理跑它的 __main__）
           *coredevice_args(),
           # 内置视觉服务（RapidOCR + onnxruntime + YOLOX；模型在 assets/bin/models/yolox_tiny.onnx）
           "--collect-all", "rapidocr", "--collect-all", "onnxruntime",
           "--hidden-import", "services.vision.app", "--hidden-import", "services.vision.ocr_onnx.app",
           "--hidden-import", "services.vision.yolo_onnx",
           *copy_metadata_args(),
           *bundle_data_args(repo_p),
           str(entry)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=str(repo_p))
    rt = out / "phonectl"
    binary = rt / ("phonectl.exe" if sys.platform == "win32" else "phonectl")
    if r.returncode != 0 or not binary.exists():
        raise RuntimeError(f"PyInstaller 构建失败(rc={r.returncode}): {(r.stderr or r.stdout).strip()[-400:]}")
    return rt


def copy_licenses(resources: Path, repo_p: Path) -> list[str]:
    """把第三方许可文本拷进 `Contents/Resources/licenses/`（验收项：THIRD_PARTY_LICENSES.md + adb/ffmpeg 许可文本）。"""
    lic_dir = resources / "licenses"
    if not lic_dir.is_dir():
        lic_dir.mkdir(parents=True, exist_ok=True)
    copied: list[str] = []
    sources: list[tuple[Path, str]] = [
        (repo_p / "THIRD_PARTY_LICENSES.md", "THIRD_PARTY_LICENSES.md"),
        (repo_p / "third_party" / "bin" / bin_platform() / "NOTICE.txt", "NOTICE.txt"),
        (repo_p / "third_party" / "bin" / bin_platform() / "COPYING.LGPLv2.1", "COPYING.LGPLv2.1"),
        (repo_p / "third_party" / "bin" / bin_platform() / "LICENSE.ffmpeg.txt", "LICENSE.ffmpeg.txt"),
        (repo_p / "third_party" / "bin" / bin_platform() / "LICENSE.node.txt", "LICENSE.node.txt"),
        (repo_p / "third_party" / "scrcpy" / "README.md", "scrcpy-server-README.md"),
        (repo_p / "third_party" / "iphone-use" / "LICENSE", "iphone-use-LICENSE.txt"),
        (repo_p / "packaging" / "desktop" / "agent" / "dsh" / "node_modules" / "@deepseek-ai"
         / "dsh" / "LICENSE", "DeepSeek-Harness-LICENSE.txt"),
    ]
    for src, dest_name in sources:
        if src.is_file():
            shutil.copyfile(src, lic_dir / dest_name)
            copied.append(dest_name)
    return copied


def dmg_readme(name: str, version: str) -> str:
    """dmg 里附带的「首次打开说明」正文（中文；未公证版需要手动放行）。"""
    return f"""{name} {version}（macOS）首次打开说明
=====================================

1. 把 {name}.app 拖到「应用程序」(Applications) 文件夹。

2. 首次打开（本安装包未做 Apple 开发者公证，直接双击会提示「无法验证开发者」）：
   · macOS 14 及更早：在「应用程序」里「右键 → 打开」，弹窗里再点「打开」，之后可正常双击；
   · macOS 15 及以上：右键「打开」已被苹果移除，请到 系统设置 → 隐私与安全性 → 底部点「仍要打开」。
   最省事的办法：先拖进「应用程序」，再在「终端」里执行下面这行，之后直接双击即可：
       xattr -dr com.apple.quarantine /Applications/{name}.app

3. 打开后会自动启动本机控制面（http://127.0.0.1:8840）并打开设备墙（设备墙会带 token）。
   再双击一次：如果控制面已经在运行，会直接打开设备墙，不会重复启动。

4. 内置组件（不需要另外安装）：adb、ffmpeg（LGPL 最小构建）、scrcpy-server。
   iPhone 走内置 CoreDevice（不需要 Xcode）：首次连接会自动挂载 DeveloperDiskImage（要联网下载）；
   也可手动执行：/Applications/{name}.app/Contents/Resources/bin/phonectl pmd3 -- mounter auto-mount
   Web 设备需要本机 Chrome/Chromium。

5. 数据目录：~/Library/Application Support/phone-ctl
   （token、AI 设置、日志 desktop-serve.log、数据库都放这里）。

6. 更新 / AI 设置：设备墙右上角「⋯」→「关于」/「AI 设置」。
   Agent 会话：菜单「PhoneCtl → 打开 Agent 会话」或「⋯ → Agent 会话 ↗」。运行时（Node 24 + DSH）已随包内置，
   首次点击会自动拉起本机 8830 服务（等 5~10 秒）；AI 模型在「AI 设置」里配置。

7. 第三方许可与声明：{name}.app/Contents/Resources/licenses/ 目录。

8. 命令行用法（排障）：
       /Applications/{name}.app/Contents/Resources/bin/phonectl client status
       /Applications/{name}.app/Contents/Resources/bin/phonectl client logs
       /Applications/{name}.app/Contents/Resources/bin/phonectl client doctor
"""


def build_app(out_dir: str | Path, *, repo: str | Path | None = None, name: str = "PhoneCtl",
              display_name: str = "phone-ctl", bundle_id: str = "com.phonectl.desktop",
              version: str = "0.1.0", icon: str | Path | None = None,
              runtime_dir: str | Path | None = None) -> Path:
    repo_p = Path(repo or ROOT).resolve()
    out = Path(out_dir)
    app = out / f"{name}.app"
    if app.exists():
        shutil.rmtree(app)
    macos = app / "Contents" / "MacOS"
    resources = app / "Contents" / "Resources"
    macos.mkdir(parents=True, exist_ok=True)
    resources.mkdir(parents=True, exist_ok=True)
    exe_name = "phone-ctl-launcher"
    exe = macos / exe_name
    standalone = runtime_dir is not None
    if standalone:
        src_rt = Path(runtime_dir)
        if not (src_rt / "phonectl").exists():
            raise RuntimeError(f"runtime_dir 缺少可执行文件 phonectl: {src_rt}")
        shutil.copytree(src_rt, resources / "runtime", symlinks=True)
        exe.write_text(standalone_launcher_script(), encoding="utf-8")
    else:
        exe.write_text(launcher_script(repo_p), encoding="utf-8")
    exe.chmod(0o755)
    info = {
        "CFBundleName": name,
        "CFBundleDisplayName": display_name,
        "CFBundleIdentifier": bundle_id,
        "CFBundleVersion": str(version),
        "CFBundleShortVersionString": str(version),
        "CFBundlePackageType": "APPL",
        "CFBundleExecutable": exe_name,
        "CFBundleInfoDictionaryVersion": "6.0",
        "LSMinimumSystemVersion": "12.0",
        "NSHighResolutionCapable": True,
        "NSHumanReadableCopyright": "phone-ctl",
    }
    if not standalone:
        info["LSEnvironment"] = {"PHONECTL_HOME": str(repo_p)}
    with open(app / "Contents" / "Info.plist", "wb") as f:
        plistlib.dump(info, f)
    if icon:
        ic = Path(icon)
        if ic.exists() and ic.suffix.lower() == ".icns":
            shutil.copyfile(ic, resources / "AppIcon.icns")
            info["CFBundleIconFile"] = "AppIcon"
            with open(app / "Contents" / "Info.plist", "wb") as f:
                plistlib.dump(info, f)
    copy_licenses(resources, repo_p)
    return app


def build_dmg(app: Path, out_dir: str | Path, *, name: str = "PhoneCtl", version: str = "0.1.0") -> Path:
    hdiutil = shutil.which("hdiutil")
    if not hdiutil:
        raise RuntimeError("缺少 hdiutil（仅 macOS 可打 DMG）")
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    dmg = out / f"{name}-{version}.dmg"
    with tempfile.TemporaryDirectory(prefix="phonectl-dmg-", dir=str(out)) as td:
        staging = Path(td)
        shutil.copytree(app, staging / app.name, symlinks=True)
        # 首次打开说明（未公证版需右键打开；含排障命令与数据目录说明）
        (staging / "README.txt").write_text(dmg_readme(name, version), encoding="utf-8")
        # 附带一个 Applications 快捷方式提示用户拖入
        try:
            os.symlink("/Applications", staging / "Applications")
        except OSError:
            pass
        r = subprocess.run([hdiutil, "create", "-volname", f"{name} {version}", "-srcfolder", str(staging),
                            "-ov", "-format", "UDZO", str(dmg)], capture_output=True, text=True, timeout=900)
        if r.returncode != 0 or not dmg.exists():
            raise RuntimeError(f"hdiutil 创建 DMG 失败: {r.stderr.strip()[:300]}")
    return dmg


def sign_app(app: str | Path, identity: str = "-") -> dict[str, Any]:
    """codesign 签名 .app 并校验。identity="-" 为 ad-hoc（无证书，不解决 Gatekeeper 未验证提示）。"""
    import subprocess

    codesign = shutil.which("codesign")
    if not codesign:
        raise RuntimeError("缺少 codesign（仅 macOS 可签名）")
    cmd = [codesign, "--force", "--deep", "--sign", str(identity), str(app)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise RuntimeError(f"codesign 签名失败: {r.stderr.strip()[:300]}")
    v = subprocess.run([codesign, "--verify", "--deep", "--strict", "--verbose=2", str(app)],
                       capture_output=True, text=True, timeout=60)
    if v.returncode != 0:
        raise RuntimeError(f"codesign 校验失败: {v.stderr.strip()[:300]}")
    return {"signed": True, "identity": str(identity), "verify": v.stderr.strip() or "valid"}


def notarize(dmg: str | Path, *, keychain_profile: str | None = None, apple_id: str | None = None,
             team_id: str | None = None, password: str | None = None, timeout: int = 1800,
             runner: Any = None) -> dict[str, Any]:
    """提交 Apple notarytool 公证并 stapler。优先 keychain_profile；否则 apple_id/team_id/password。"""
    import subprocess

    xcrun = shutil.which("xcrun")
    if not xcrun:
        raise RuntimeError("缺少 xcrun（仅 macOS 可公证）")
    if not keychain_profile and not (apple_id and team_id and password):
        raise ValueError("需要 --keychain-profile 或 apple-id + team-id + password")
    cmd = [xcrun, "notarytool", "submit", str(dmg), "--wait"]
    if keychain_profile:
        cmd += ["--keychain-profile", keychain_profile]
    else:
        cmd += ["--apple-id", str(apple_id), "--team-id", str(team_id), "--password", str(password)]
    run = runner or subprocess.run
    r = run(cmd, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(f"notarytool 公证失败: {(r.stderr or r.stdout).strip()[:400]}")
    st = run([xcrun, "stapler", "staple", str(dmg)], capture_output=True, text=True, timeout=120)
    if st.returncode != 0:
        raise RuntimeError(f"stapler 失败: {(st.stderr or st.stdout).strip()[:300]}")
    return {"notarized": True, "submit_output": (r.stdout or "").strip()[-500:], "staple": (st.stdout or st.stderr).strip()}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="构建 phone-ctl macOS .app / .dmg")
    ap.add_argument("--out", default="dist")
    ap.add_argument("--repo", default=str(ROOT))
    ap.add_argument("--name", default="PhoneCtl")
    ap.add_argument("--display-name", default="phone-ctl")
    ap.add_argument("--bundle-id", default="com.phonectl.desktop")
    ap.add_argument("--version", default="0.1.0")
    ap.add_argument("--icon", default=None, help="可选 .icns 图标（默认用 packaging/desktop/AppIcon.icns，若存在）")
    ap.add_argument("--dmg", action="store_true", help="同时生成 DMG（macOS hdiutil）")
    ap.add_argument("--sign-identity", default=None,
                    help='codesign 身份（如 "Developer ID Application: ..."；传 "-" 为 ad-hoc 签名）')
    ap.add_argument("--notarize", action="store_true", help="对 DMG 提交 Apple notarytool 并 stapler（需 --keychain-profile 或账号参数）")
    ap.add_argument("--keychain-profile", default=None, help="notarytool keychain profile（推荐）")
    ap.add_argument("--apple-id", default=None)
    ap.add_argument("--team-id", default=None)
    ap.add_argument("--standalone", action="store_true",
                    help="用 PyInstaller 构建内置 Python 运行时并打进 .app（不依赖仓库 .venv；需要 pyinstaller，耗时数分钟）")
    ap.add_argument("--runtime-dir", default=None,
                    help="复用已有的 PyInstaller onedir 运行时目录（避免重复构建；结构需含可执行文件 phonectl）")
    ap.add_argument("--skip-bins-verify", action="store_true",
                    help="跳过内置二进制（adb/ffmpeg）校验（仅调试用；正式构建缺件必须失败）")
    ap.add_argument("--password-env", default="NOTARYTOOL_PASSWORD", help="从该环境变量读取 app 专用密码，避免命令行泄露")
    args = ap.parse_args(argv)
    if not args.icon:
        default_icon = Path(args.repo).resolve() / "packaging" / "desktop" / "AppIcon.icns"
        if default_icon.is_file():
            args.icon = str(default_icon)
    runtime_dir = Path(args.runtime_dir) if args.runtime_dir else None
    if args.standalone and runtime_dir is None:
        if not args.skip_bins_verify and os.environ.get("PHONECTL_SKIP_BINS_VERIFY") != "1":
            problems = verify_bins(Path(args.repo).resolve())
            if problems:
                raise SystemExit(
                    "✘ 内置二进制未就绪，先执行：python3 packaging/desktop/fetch_bins.py --fetch\n  - "
                    + "\n  - ".join(problems)
                )
        runtime_dir = build_pyinstaller_runtime(args.repo, Path(args.out) / "_runtime")
    app = build_app(args.out, repo=args.repo, name=args.name, display_name=args.display_name,
                    bundle_id=args.bundle_id, version=args.version, icon=args.icon, runtime_dir=runtime_dir)
    print(f"app: {app}")
    if args.sign_identity:
        res = sign_app(app, args.sign_identity)
        print(f"signed: identity={res['identity']} verify={res['verify']}")
    if args.dmg:
        dmg = build_dmg(app, args.out, name=args.name, version=args.version)
        print(f"dmg: {dmg}")
        if args.notarize:
            password = os.environ.get(args.password_env) if not args.keychain_profile else None
            res = notarize(dmg, keychain_profile=args.keychain_profile, apple_id=args.apple_id,
                           team_id=args.team_id, password=password)
            print(f"notarized: {res['notarized']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
