from __future__ import annotations

import importlib.util
import json
import os
import plistlib
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("build_app", ROOT / "packaging" / "desktop" / "build_app.py")
assert _spec and _spec.loader
build_app_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build_app_mod)


def test_build_macos_app_structure_and_launcher(tmp_path: Path):
    app = build_app_mod.build_app(tmp_path / "dist", repo=ROOT, version="9.9.9")
    assert app.name == "PhoneCtl.app" and (app / "Contents" / "MacOS").is_dir()
    info = plistlib.loads((app / "Contents" / "Info.plist").read_bytes())
    assert info["CFBundleIdentifier"] == "com.phonectl.desktop"
    assert info["CFBundleShortVersionString"] == "9.9.9" and info["CFBundleExecutable"] == "phone-ctl-launcher"
    assert info["LSEnvironment"]["PHONECTL_HOME"] == str(ROOT.resolve())
    exe = app / "Contents" / "MacOS" / "phone-ctl-launcher"
    assert exe.exists() and stat.S_IMODE(exe.stat().st_mode) & 0o111
    text = exe.read_text()
    assert "phonectl setup --non-interactive" in text and "phonectl serve" in text and "http://127.0.0.1:8840" in text
    # 传参模式：透传 python -m phonectl --help
    r = subprocess.run([str(exe), "--help"], capture_output=True, text=True, env={**os.environ, "PHONECTL_HOME": str(ROOT)},
                       timeout=30)
    assert r.returncode == 0 and "usage: phonectl" in r.stdout and "setup" in r.stdout


def test_build_macos_app_noarg_uses_running_server(tmp_path: Path):
    # 假仓库 + 假 curl/open：模拟控制面已运行，双击应直接 open 设备墙且不启动新进程
    repo = tmp_path / "repo"
    (repo / ".venv" / "bin").mkdir(parents=True)
    py = repo / ".venv" / "bin" / "python"
    py.write_text("#!/bin/sh\nexit 0\n")
    py.chmod(0o755)
    app = build_app_mod.build_app(tmp_path / "dist", repo=repo)
    exe = app / "Contents" / "MacOS" / "phone-ctl-launcher"
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    opened = tmp_path / "opened.txt"
    (fakebin / "curl").write_text("#!/bin/sh\nexit 0\n")
    (fakebin / "curl").chmod(0o755)
    (fakebin / "open").write_text(f'#!/bin/sh\necho "$1" > "{opened}"\nexit 0\n')
    (fakebin / "open").chmod(0o755)
    env = {**os.environ, "PHONECTL_HOME": str(repo), "PATH": f"{fakebin}:{os.environ.get('PATH', '')}"}
    r = subprocess.run([str(exe)], capture_output=True, text=True, env=env, timeout=20)
    assert r.returncode == 0, r.stderr
    assert opened.read_text().strip() == "http://127.0.0.1:8840"


def test_build_macos_app_standalone_runtime(tmp_path: Path):
    # 假 PyInstaller onedir 运行时：可执行文件 + _internal 目录
    rt = tmp_path / "runtime"
    (rt / "_internal").mkdir(parents=True)
    (rt / "_internal" / "sub.txt").write_text("bundle-data", encoding="utf-8")
    binp = rt / "phonectl"
    binp.write_text("#!/bin/sh\necho \"ARGS:$*\"\nexit 0\n", encoding="utf-8")
    binp.chmod(0o755)
    app = build_app_mod.build_app(tmp_path / "dist", repo=ROOT, version="9.9.10", runtime_dir=rt)
    info = plistlib.loads((app / "Contents" / "Info.plist").read_bytes())
    assert info["CFBundleShortVersionString"] == "9.9.10" and info["CFBundleExecutable"] == "phone-ctl-launcher"
    assert "LSEnvironment" not in info  # 不再依赖仓库 PHONECTL_HOME
    exe = app / "Contents" / "MacOS" / "phone-ctl-launcher"
    text = exe.read_text()
    assert "Resources/runtime" in text and "PHONECTL_RUNTIME" in text
    assert 'exec "$BIN" client launch' in text  # 启动逻辑在 Python 侧（跨平台一份实现）
    assert "curl" not in text and "open " not in text
    assert ".venv" not in text and "python3" not in text
    bundled = app / "Contents" / "Resources" / "runtime"
    assert (bundled / "phonectl").exists() and stat.S_IMODE((bundled / "phonectl").stat().st_mode) & 0o111
    assert (bundled / "_internal" / "sub.txt").read_text() == "bundle-data"
    # 传参模式：透传内置运行时
    r = subprocess.run([str(exe), "devices"], capture_output=True, text=True, timeout=20,
                       env={**os.environ, "PHONECTL_RUNTIME": str(bundled)})
    assert r.returncode == 0 and "ARGS:devices" in r.stdout
    # 双击（无参数）→ 交给 `client launch`
    r2 = subprocess.run([str(exe)], capture_output=True, text=True, timeout=20,
                        env={**os.environ, "PHONECTL_RUNTIME": str(bundled)})
    assert r2.returncode == 0 and "ARGS:client launch" in r2.stdout
    # runtime_dir 缺可执行文件要提前报错
    bad = tmp_path / "badrt"
    bad.mkdir()
    with pytest.raises(RuntimeError):
        build_app_mod.build_app(tmp_path / "dist2", runtime_dir=bad)


def test_build_app_with_icon_sets_plist_and_copies(tmp_path: Path):
    """给了 .icns：拷进 Resources/AppIcon.icns 且 Info.plist 写 CFBundleIconFile=AppIcon。"""
    icns = ROOT / "packaging" / "desktop" / "AppIcon.icns"
    assert icns.is_file(), "缺少 packaging/desktop/AppIcon.icns（python3 packaging/desktop/make_icon.py）"
    app = build_app_mod.build_app(tmp_path / "dist", repo=ROOT, version="0.0.3-test", icon=icns)
    assert (app / "Contents" / "Resources" / "AppIcon.icns").is_file()
    info = plistlib.loads((app / "Contents" / "Info.plist").read_bytes())
    assert info.get("CFBundleIconFile") == "AppIcon"


def test_make_icon_script_generates_icon_files(tmp_path: Path):
    ico = tmp_path / "AppIcon.icns"
    r = subprocess.run([sys.executable, str(ROOT / "packaging" / "desktop" / "make_icon.py"),
                        "--out", str(ico), "--size", "128"], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    assert ico.with_suffix(".ico").is_file() and ico.with_suffix(".ico").stat().st_size > 500
    assert ico.with_suffix(".png").is_file()
    if sys.platform == "darwin":
        assert ico.is_file() and ico.stat().st_size > 1000



def test_check_pyinstaller_runtime_verifies_bins_before_standalone(tmp_path: Path):
    """--standalone 缺内置二进制必须直接失败（不生成没带二进制的包）。"""
    repo = tmp_path / "repo"
    (repo / "packaging" / "desktop").mkdir(parents=True)
    (repo / "packaging" / "desktop" / "fetch_bins.py").write_text(
        (ROOT / "packaging" / "desktop" / "fetch_bins.py").read_text(encoding="utf-8"), encoding="utf-8")
    lock = {"version": 1, "assets": [{"name": "ffmpeg", "platform": build_app_mod.bin_platform(),
                                      "kind": "archive", "url": "https://example.invalid/f.zip",
                                      "files": [{"path": "ffmpeg", "sha256": "0" * 64}]}]}
    (repo / "packaging" / "desktop" / "bins.lock.json").write_text(json.dumps(lock), encoding="utf-8")
    with pytest.raises(SystemExit) as e:
        build_app_mod.main(["--standalone", "--out", str(tmp_path / "out"), "--repo", str(repo)])
    assert "内置二进制未就绪" in str(e.value) and "fetch_bins.py --fetch" in str(e.value)


def test_bundle_data_args_carry_web_runtime_bins_and_licenses(tmp_path: Path):
    """PyInstaller 必须带上 web/ 与 runtime/js（否则 / 页面 404、host-js 缺桥），有内置二进制/许可时也带上。"""
    repo = tmp_path / "repo"
    (repo / "web" / "js").mkdir(parents=True)
    (repo / "runtime" / "js").mkdir(parents=True)
    (repo / "third_party" / "scrcpy").mkdir(parents=True)
    (repo / "THIRD_PARTY_LICENSES.md").write_text("lic", encoding="utf-8")
    bdir = repo / "third_party" / "bin" / build_app_mod.bin_platform()
    bdir.mkdir(parents=True)
    (bdir / "adb").write_text("x")
    args = build_app_mod.bundle_data_args(repo)
    joined = " ".join(args)
    sep = os.pathsep
    assert f"{repo / 'web'}{sep}web" in joined
    assert f"{repo / 'runtime' / 'js'}{sep}runtime/js" in joined
    assert f"{bdir}{sep}assets/bin" in joined
    assert f"{repo / 'third_party' / 'scrcpy'}{sep}assets/scrcpy" in joined
    assert f"{repo / 'THIRD_PARTY_LICENSES.md'}{sep}licenses" in joined
    # 只有 web/ 的最小仓库也要能出参数（绝不缺 web/runtime）
    minimal = tmp_path / "min"
    (minimal / "web").mkdir(parents=True)
    (minimal / "runtime" / "js").mkdir(parents=True)
    joined2 = " ".join(build_app_mod.bundle_data_args(minimal))
    assert f"{minimal / 'web'}{sep}web" in joined2 and "assets/bin" not in joined2
    # 随包默认 profiles/templates（冻结态首次运行铺到数据目录；缺了流程面板会 400）
    (repo / "profiles").mkdir()
    (repo / "profiles" / "flows.json").write_text("{}", encoding="utf-8")
    (repo / "templates").mkdir()
    joined3 = " ".join(build_app_mod.bundle_data_args(repo))
    assert f"{repo / 'profiles'}{sep}profiles" in joined3 and f"{repo / 'templates'}{sep}templates" in joined3


def test_verify_bins_reports_missing_and_fetch_hint(tmp_path: Path):
    """构建前缺内置二进制必须能报出来（不生成没带二进制的包）。"""
    repo = tmp_path / "repo"
    (repo / "packaging" / "desktop").mkdir(parents=True)
    src = (ROOT / "packaging" / "desktop" / "fetch_bins.py").read_text(encoding="utf-8")
    (repo / "packaging" / "desktop" / "fetch_bins.py").write_text(src, encoding="utf-8")
    lock = {"version": 1, "assets": [{
        "name": "adb", "platform": build_app_mod.bin_platform(), "kind": "archive", "url": "https://example.invalid/x.zip",
        "files": [{"path": "adb", "sha256": "0" * 64}]}]}
    (repo / "packaging" / "desktop" / "bins.lock.json").write_text(json.dumps(lock), encoding="utf-8")
    problems = build_app_mod.verify_bins(repo)
    assert problems and "adb" in problems[0]


@pytest.mark.skipif(sys.platform != "darwin", reason="PyInstaller 打包参数含 macOS Vision 模块")
def test_build_pyinstaller_runtime_command_and_failure(tmp_path: Path):
    calls = []
    fake = tmp_path / "fake-pyinstaller"
    fake.write_text(
        "#!/usr/bin/env python3\n"
        "import os, sys, pathlib\n"
        f"open({str(tmp_path / 'args.txt')!r}, 'w').write(' '.join(sys.argv[1:]))\n"
        "if os.environ.get('FAKE_FAIL') == '1':\n"
        "    print('boom', file=sys.stderr); sys.exit(3)\n"
        "dist = pathlib.Path(sys.argv[sys.argv.index('--distpath') + 1]) / 'phonectl'\n"
        "(dist / 'phonectl').parent.mkdir(parents=True, exist_ok=True)\n"
        "(dist / 'phonectl').write_text('#!/bin/sh\\nexit 0\\n')\n"
        "(dist / 'phonectl').chmod(0o755)\n", encoding="utf-8")
    fake.chmod(0o755)
    out = tmp_path / "out"
    rt = build_app_mod.build_pyinstaller_runtime(ROOT, out, pyinstaller=str(fake))
    assert (rt / "phonectl").exists()
    args = (tmp_path / "args.txt").read_text()
    for needle in ("--onedir", "--name phonectl", "--collect-all uvicorn", "--collect-all apscheduler",
                   "--hidden-import mcp.server.mcpserver", "--hidden-import Vision",
                   "--add-data", "web", "runtime/js", "packaging/desktop/entry.py"):
        assert needle in args, needle
    calls.append(args)
    import os as _os
    _os.environ["FAKE_FAIL"] = "1"
    try:
        with pytest.raises(RuntimeError) as e:
            build_app_mod.build_pyinstaller_runtime(ROOT, tmp_path / "out2", pyinstaller=str(fake))
        assert "PyInstaller 构建失败" in str(e.value)
    finally:
        _os.environ.pop("FAKE_FAIL", None)


@pytest.mark.skipif(sys.platform != "darwin" or not shutil.which("hdiutil"), reason="仅 macOS 且需 hdiutil")
def test_build_dmg(tmp_path: Path):
    app = build_app_mod.build_app(tmp_path / "dist", repo=ROOT, version="0.0.1-test")
    dmg = build_app_mod.build_dmg(app, tmp_path / "dist", name="PhoneCtl", version="0.0.1-test")
    assert dmg.exists() and dmg.stat().st_size > 1000
    r = subprocess.run(["hdiutil", "imageinfo", str(dmg)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and "UDZO" in r.stdout


def test_build_app_copies_licenses_into_resources(tmp_path: Path):
    """验收项：Contents/Resources/licenses/ 有 THIRD_PARTY_LICENSES.md 及 adb/ffmpeg 许可文本。"""
    app = build_app_mod.build_app(tmp_path / "dist", repo=ROOT, version="0.0.4-test")
    lic = app / "Contents" / "Resources" / "licenses"
    main_lic = lic / "THIRD_PARTY_LICENSES.md"
    assert main_lic.is_file() and ROOT.joinpath("THIRD_PARTY_LICENSES.md").read_text(encoding="utf-8") == main_lic.read_text(encoding="utf-8")
    txt = main_lic.read_text(encoding="utf-8")
    assert "adb" in txt and "ffmpeg" in txt and "LGPL-2.1-or-later" in txt
    bin_dir = ROOT / "third_party" / "bin" / build_app_mod.bin_platform()
    if bin_dir.is_dir():
        assert (lic / "NOTICE.txt").is_file() and (lic / "NOTICE.txt").stat().st_size > 1000
        assert (lic / "COPYING.LGPLv2.1").is_file()
        if (bin_dir / "LICENSE.node.txt").is_file():
            assert (lic / "LICENSE.node.txt").is_file()
    if (ROOT / "third_party" / "scrcpy" / "README.md").is_file():
        assert (lic / "scrcpy-server-README.md").is_file()


def test_dmg_readme_text_covers_first_open_steps():
    text = build_app_mod.dmg_readme("PhoneCtl", "1.2.3")
    assert "PhoneCtl 1.2.3" in text
    assert "拖到「应用程序」" in text and "右键 → 打开" in text
    assert "xattr -dr com.apple.quarantine /Applications/PhoneCtl.app" in text
    assert "http://127.0.0.1:8840" in text and "Application Support/phone-ctl" in text
    assert "关于" in text and "Contents/Resources/licenses/" in text
    assert "client doctor" in text


@pytest.mark.skipif(sys.platform != "darwin" or not shutil.which("hdiutil"), reason="仅 macOS 且需 hdiutil")
def test_build_dmg_contains_readme(tmp_path: Path):
    app = build_app_mod.build_app(tmp_path / "dist", repo=ROOT, version="0.0.3-test")
    dmg = build_app_mod.build_dmg(app, tmp_path / "dist", name="PhoneCtl", version="0.0.3-test")
    mnt = tmp_path / "mnt"
    mnt.mkdir()
    att = subprocess.run(["hdiutil", "attach", str(dmg), "-nobrowse", "-noautoopen", "-mountpoint", str(mnt)],
                         capture_output=True, text=True, timeout=120)
    assert att.returncode == 0, att.stderr
    try:
        readme = mnt / "README.txt"
        assert readme.is_file(), "dmg 根目录缺少 README.txt"
        t = readme.read_text(encoding="utf-8")
        assert "拖到「应用程序」" in t and "右键 → 打开" in t and "xattr -dr com.apple.quarantine" in t
        assert (mnt / "PhoneCtl.app").is_dir()
        lic = mnt / "PhoneCtl.app" / "Contents" / "Resources" / "licenses" / "THIRD_PARTY_LICENSES.md"
        assert lic.is_file()
    finally:
        subprocess.run(["hdiutil", "detach", str(mnt)], capture_output=True, text=True, timeout=60)


@pytest.mark.skipif(sys.platform != "darwin" or not shutil.which("codesign"), reason="仅 macOS codesign")
def test_sign_app_adhoc_and_verify(tmp_path: Path):
    app = build_app_mod.build_app(tmp_path / "dist", repo=ROOT, version="0.0.2-test")
    res = build_app_mod.sign_app(app, "-")
    assert res["signed"] is True and res["identity"] == "-"
    v = subprocess.run(["codesign", "--verify", "--deep", "--strict", str(app)], capture_output=True, text=True, timeout=30)
    assert v.returncode == 0, v.stderr
    dv = subprocess.run(["codesign", "-dv", "--verbose=2", str(app)], capture_output=True, text=True, timeout=30)
    assert "Signature=adhoc" in dv.stderr


@pytest.mark.skipif(sys.platform != "darwin", reason="notarytool / xcrun 仅 macOS")
def test_notarize_builds_commands_and_handles_failure(tmp_path: Path):
    calls = []

    class R:
        def __init__(self, rc=0, out="", err=""):
            self.returncode = rc
            self.stdout = out
            self.stderr = err

    def fake_runner(cmd, **kw):
        calls.append(cmd)
        if "notarytool" in cmd:
            return R(0, "status: Accepted", "")
        return R(0, "The staple and validate action worked!", "")

    res = build_app_mod.notarize(tmp_path / "x.dmg", keychain_profile="AC_PASSWORD", runner=fake_runner)
    assert res["notarized"] is True and "Accepted" in res["submit_output"]
    assert calls[0][:4] == [shutil.which("xcrun"), "notarytool", "submit", str(tmp_path / "x.dmg")]
    assert "--keychain-profile" in calls[0] and "AC_PASSWORD" in calls[0] and "--wait" in calls[0]
    assert calls[1][1:] == ["stapler", "staple", str(tmp_path / "x.dmg")]
    # apple id + password 方式
    calls.clear()
    build_app_mod.notarize(tmp_path / "x.dmg", apple_id="a@b.com", team_id="TEAM123456", password="app-pass", runner=fake_runner)
    cmd = calls[0]
    assert "--apple-id" in cmd and "a@b.com" in cmd and "--password" in cmd and "app-pass" in cmd
    # 缺少凭据报错
    with pytest.raises(ValueError):
        build_app_mod.notarize(tmp_path / "x.dmg")
    # notarytool 失败抛错
    def bad_runner(cmd, **kw):
        return R(1, "", "Invalid credentials")
    with pytest.raises(RuntimeError) as e:
        build_app_mod.notarize(tmp_path / "x.dmg", keychain_profile="bad", runner=bad_runner)
    assert "公证失败" in str(e.value)
