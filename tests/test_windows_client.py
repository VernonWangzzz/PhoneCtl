"""Windows 客户端（M4.5）脚手架测试：资产锁、打包参数、Electron 壳构建、绿色 zip 更新交接脚本。"""
from __future__ import annotations

import importlib.util
import json
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[1]


def _load(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, REPO / rel)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _write_zip(path: Path, members: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for n, b in members.items():
            zf.writestr(n, b)
    return path


# ---------------------------------------------------------------- 资产锁
def test_windows_assets_in_lock():
    lock = json.loads((REPO / "packaging" / "desktop" / "bins.lock.json").read_text(encoding="utf-8"))
    win = {a["name"]: a for a in lock["assets"] if a["platform"] == "windows-x86_64"}
    assert {"adb", "ffmpeg", "node", "yolox_tiny"} <= set(win)
    adb = win["adb"]
    assert adb["version"] == "37.0.4" and "platform-tools_r37.0.4-win.zip" in adb["url"]
    adb_files = {f["path"] for f in adb["files"]}
    assert {"adb.exe", "AdbWinApi.dll", "AdbWinUsbApi.dll", "NOTICE.txt"} <= adb_files
    ff = win["ffmpeg"]
    assert "win64-lgpl" in ff["url"] and "autobuild-" in ff["url"]  # 钉死 tag 保证 sha256 稳定
    assert {f["path"] for f in ff["files"]} == {"ffmpeg.exe", "LICENSE.ffmpeg.txt"}
    assert win["node"]["files"][0]["path"] == "node.exe"
    assert win["yolox_tiny"]["kind"] == "file"
    for a in win.values():
        for f in a["files"]:
            assert len(f["sha256"]) == 64


def test_fetch_bins_verify_windows_reports_missing(tmp_path):
    fb = _load("phonectl_fetch_bins", "packaging/desktop/fetch_bins.py")
    problems = fb.verify(tmp_path, "windows-x86_64")
    assert problems and any("adb" in p for p in problems) and any("ffmpeg" in p for p in problems)


# ---------------------------------------------------------------- 打包参数
def test_bundle_data_args_windows_sep_and_bin_platform(tmp_path):
    ba = _load("phonectl_build_app", "packaging/desktop/build_app.py")
    (tmp_path / "web").mkdir()
    (tmp_path / "runtime" / "js").mkdir(parents=True)
    binp = tmp_path / "third_party" / "bin" / "windows-x86_64"
    binp.mkdir(parents=True)
    (binp / "adb.exe").write_bytes(b"x")
    (tmp_path / "third_party" / "iphone-use" / "server").mkdir(parents=True)
    args = ba.bundle_data_args(tmp_path, bin_plat="windows-x86_64", sep=";")
    joined = "\n".join(args)
    assert f"{binp};assets/bin" in joined
    assert "iphone-use;iphone-use" in joined
    # 传 POSIX 分隔符时照常
    posix = "\n".join(ba.bundle_data_args(tmp_path, bin_plat="windows-x86_64", sep=":"))
    assert f"{binp}:assets/bin" in posix


def test_copy_licenses_includes_windows_ffmpeg_license(tmp_path, monkeypatch):
    ba = _load("phonectl_build_app2", "packaging/desktop/build_app.py")
    monkeypatch.setattr(ba, "bin_platform", lambda: "windows-x86_64")
    binp = tmp_path / "third_party" / "bin" / "windows-x86_64"
    binp.mkdir(parents=True)
    for n in ("NOTICE.txt", "LICENSE.ffmpeg.txt", "LICENSE.node.txt"):
        (binp / n).write_text("l", encoding="utf-8")
    (tmp_path / "THIRD_PARTY_LICENSES.md").write_text("t", encoding="utf-8")
    res = tmp_path / "res"
    res.mkdir()
    copied = ba.copy_licenses(res, tmp_path)
    assert "LICENSE.ffmpeg.txt" in copied and "LICENSE.node.txt" in copied and "NOTICE.txt" in copied
    assert (res / "licenses" / "LICENSE.ffmpeg.txt").is_file()


# ---------------------------------------------------------------- build_win.py
def _fake_win_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    elec = repo / "packaging" / "desktop" / "electron"
    (elec / "node_modules" / ".bin").mkdir(parents=True)
    (elec / "node_modules" / ".bin" / "electron-builder").write_text("#!/bin/sh\n", encoding="utf-8")
    (elec / "node_modules" / "electron" / "dist").mkdir(parents=True)
    (elec / "main.js").write_text("// m\n", encoding="utf-8")
    (elec / "preload.js").write_text("// p\n", encoding="utf-8")
    (elec / "package.json").write_text(json.dumps({"name": "x", "version": "0.0.0", "build": {}}), encoding="utf-8")
    (repo / "THIRD_PARTY_LICENSES.md").write_text("t", encoding="utf-8")
    return repo


def test_build_windows_success(tmp_path):
    bw = _load("phonectl_build_win", "packaging/desktop/build_win.py")
    repo = _fake_win_repo(tmp_path)
    rt = tmp_path / "rt"
    rt.mkdir()
    (rt / "phonectl.exe").write_bytes(b"exe")
    calls: list[dict] = []

    def fake_run(cmd, **kw):
        calls.append({"cmd": cmd, **kw})
        app_proj = Path(kw["cwd"])
        out = app_proj / "out"
        out.mkdir(exist_ok=True)
        members = {m: b"x" for m in bw.WIN_REQUIRED_MEMBERS if m != "README.txt"}
        with zipfile.ZipFile(out / "PhoneCtl-0.1.0-win-x64.zip", "w") as zf:
            for n, b in members.items():
                zf.writestr(n, b)
        return SimpleNamespace(returncode=0, stdout="ok", stderr="")

    res = bw.build_windows(tmp_path / "dist", repo=repo, version="0.1.0", runtime_dir=rt, run=fake_run)
    assert res["ok"] and Path(res["zip"]).name == "PhoneCtl-0.1.0-win-x64.zip" and Path(res["zip"]).is_file()
    assert res.get("sha256") and len(res["sha256"]) == 64
    with zipfile.ZipFile(res["zip"]) as zf:
        assert "README.txt" in zf.namelist()
    cmd = calls[0]["cmd"]
    if sys.platform == "win32":
        assert cmd[:4] == ["cmd", "/d", "/s", "/c"] and "electron-builder.cmd" in cmd[4] and "--win zip" in cmd[4]
    else:
        assert cmd[:3] == [str(repo / "packaging/desktop/electron/node_modules/.bin/electron-builder"), "--win", "zip"]
    assert "--x64" in " ".join(map(str, cmd)) and calls[0]["env"]["CSC_IDENTITY_AUTO_DISCOVERY"] == "false"
    # licenses 拷进 sidecar/licenses（随 extraResources → resources/bin/licenses）
    assert (tmp_path / "dist" / "_win_stage" / "sidecar" / "licenses" / "THIRD_PARTY_LICENSES.md").is_file()


def test_build_windows_failures(tmp_path):
    bw = _load("phonectl_build_win2", "packaging/desktop/build_win.py")
    repo = _fake_win_repo(tmp_path)
    rt = tmp_path / "rt"
    rt.mkdir()
    (rt / "phonectl.exe").write_bytes(b"exe")

    def bad_run(cmd, **kw):
        return SimpleNamespace(returncode=1, stdout="", stderr="boom")

    with pytest.raises(RuntimeError) as e1:
        bw.build_windows(tmp_path / "d1", repo=repo, runtime_dir=rt, run=bad_run)
    assert "electron-builder 失败" in str(e1.value)

    def empty_run(cmd, **kw):
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    with pytest.raises(RuntimeError) as e2:
        bw.build_windows(tmp_path / "d2", repo=repo, runtime_dir=rt, run=empty_run)
    assert "未产出 zip" in str(e2.value)

    empty_rt = tmp_path / "emptyrt"
    empty_rt.mkdir()
    with pytest.raises(RuntimeError) as e3:
        bw.build_windows(tmp_path / "d3", repo=repo, runtime_dir=empty_rt, run=empty_run)
    assert "缺少可执行文件" in str(e3.value)


def test_electron_builder_cmd_windows(monkeypatch):
    bw = _load("phonectl_build_win3", "packaging/desktop/build_win.py")
    monkeypatch.setattr(sys, "platform", "win32")
    cmd = bw.electron_builder_cmd(Path("/nonexistent/repo"))
    assert cmd.endswith("electron-builder.cmd")


# ---------------------------------------------------------------- 更新（Windows 绿色 zip）
def test_win_exe_in_zip(tmp_path):
    from phonectl import client_update as cu

    z = _write_zip(tmp_path / "a.zip", {"PhoneCtl-0.1.0-win-x64/PhoneCtl.exe": b"x",
                                        "PhoneCtl-0.1.0-win-x64/deep/PhoneCtl.exe": b"y"})
    assert cu.win_exe_in_zip(z) == "PhoneCtl-0.1.0-win-x64/PhoneCtl.exe"
    z2 = _write_zip(tmp_path / "b.zip", {"readme.txt": b"x"})
    assert cu.win_exe_in_zip(z2) is None
    assert cu.win_exe_in_zip(tmp_path / "bad.zip") is None


def test_handoff_ps1_content(tmp_path):
    from phonectl import client_update as cu

    text = cu.handoff_ps1(target_dir=Path("C:/Apps/PhoneCtl"), package=Path("C:/dl/PhoneCtl-0.1.0-win-x64.zip"),
                          exe_name="PhoneCtl.exe", wait_pids=[111, 222], data_dir=tmp_path, open_after=True)
    for needle in ("handoff-update (win)", "Expand-Archive", "robocopy", "/MIR", "Move-Item", "Start-Process",
                   "PhoneCtl.exe", "$pidList = @(111, 222)", ".old", "exit 1", "Write-Log '== handoff-update (win) done =='"):
        assert needle in text, needle
    assert "if ('1' -eq '1')" in text
    assert "if ('0' -eq '1')" in cu.handoff_ps1(target_dir=Path("C:/Apps/PhoneCtl"), package=Path("C:/x.zip"),
                                              wait_pids=[], data_dir=tmp_path, open_after=False)
    # 单引号路径转义
    q = cu.handoff_ps1(target_dir=Path("C:/O'Brien/PhoneCtl"), package=Path("C:/x.zip"), wait_pids=[],
                       data_dir=tmp_path)
    assert str(Path("C:/O'Brien/PhoneCtl")).replace("'", "''") in q


def test_apply_update_win_writes_ps1_and_spawns(tmp_path):
    from phonectl import client_update as cu

    pkg = _write_zip(tmp_path / "PhoneCtl-0.1.0-win-x64.zip", {"PhoneCtl-0.1.0-win-x64/PhoneCtl.exe": b"x"})
    data = tmp_path / "data"
    target = tmp_path / "installed"
    spawned: list[list[str]] = []

    class P:
        pid = 4321

    def fake_spawn(cmd):
        spawned.append(list(cmd))
        return P()

    res = cu.apply_update_win(pkg, data_dir=data, target_dir=target, wait_pids=[10], spawn=fake_spawn)
    assert res["ok"] and res["target"] == str(target) and res["exe"].endswith("PhoneCtl.exe") and res["pid"] == 4321
    script = Path(res["script"])
    raw = script.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")  # utf-8-sig（PowerShell 5 读非 ASCII）
    body = raw.decode("utf-8-sig")
    assert str(target) in body and str(pkg) in body and "$pidList = @(10)" in body
    assert spawned == [["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script)]]
    assert res["warnings"] and "Authenticode" in res["warnings"][0]


def test_apply_update_win_errors(tmp_path):
    from phonectl import client_update as cu

    with pytest.raises(cu.UpdateError) as e1:
        cu.apply_update_win(tmp_path / "nope.zip", data_dir=tmp_path, target_dir=tmp_path / "t")
    assert e1.value.code == "package_not_found"
    bad = _write_zip(tmp_path / "bad.zip", {"foo.txt": b"x"})
    with pytest.raises(cu.UpdateError) as e2:
        cu.apply_update_win(bad, data_dir=tmp_path, target_dir=tmp_path / "t")
    assert e2.value.code == "no_exe_in_zip"
    good = _write_zip(tmp_path / "g.zip", {"PhoneCtl.exe": b"x"})
    with pytest.raises(cu.UpdateError) as e3:
        cu.apply_update_win(good, data_dir=tmp_path)  # 源码模式无 target_dir
    assert e3.value.code == "target_not_writable"


def test_apply_update_package_dispatches_zip(tmp_path):
    from phonectl import client_update as cu

    pkg = _write_zip(tmp_path / "PhoneCtl-0.1.0-win-x64.zip", {"PhoneCtl-0.1.0-win-x64/PhoneCtl.exe": b"x"})
    res = cu.apply_update_package(pkg, data_dir=tmp_path / "d", target_dir=tmp_path / "t",
                                  spawn=lambda cmd: SimpleNamespace(pid=1))
    assert res["ok"] and "zip" in res and res["script"].endswith("handoff-update.ps1")


# ---------------------------------------------------------------- manifest 平台键
def test_release_manifest_windows_zip_platform_key():
    rm = _load("phonectl_release_manifest", "tools/release_manifest.py")
    assert rm.platform_key_for(Path("PhoneCtl-0.1.0-win-x64.zip")) == "win32-amd64"
    assert rm.platform_key_for(Path("PhoneCtl-0.1.0-win-arm64.zip")) == "win32-arm64"
    assert rm.platform_key_for(Path("com.example.studio.agent-0.1.0-release.apk")) == "android"
    assert rm.platform_key_for(Path("PhoneCtl-0.1.0.dmg")).startswith("darwin-")


# ---------------------------------------------------------------- Electron main.js Windows 适配
def test_main_js_windows_support():
    t = (REPO / "packaging" / "desktop" / "electron" / "main.js").read_text(encoding="utf-8")
    assert "windowsHide: true" in t
    assert "'Scripts', 'python.exe'" in t
    assert "'phonectl.exe'" in t and "LOCALAPPDATA" in t


# ---------------------------------------------------------------- Windows 打包/安装目录修复（A1/A2/A4）
def test_electron_builder_argv_uses_cmd_on_windows(monkeypatch):
    bw = _load("phonectl_build_win_argv", "packaging/desktop/build_win.py")
    monkeypatch.setattr(sys, "platform", "win32")
    argv = bw.electron_builder_argv(Path("/nonexistent/repo"), "--win", "zip", "--x64")
    assert argv[:4] == ["cmd", "/d", "/s", "/c"]
    assert "electron-builder.cmd" in argv[4] and "--win zip" in argv[4]
    # POSIX 直接执行 .bin/electron-builder
    monkeypatch.setattr(sys, "platform", "darwin")
    argv2 = bw.electron_builder_argv(Path("/nonexistent/repo"), "--win", "zip")
    assert argv2[0].replace("\\", "/").endswith(".bin/electron-builder") and argv2[1:] == ["--win", "zip"]


def test_ensure_node_modules_resolves_cmd_shim(monkeypatch, tmp_path):
    be = _load("phonectl_build_electron_npm", "packaging/desktop/build_electron.py")
    calls = []
    monkeypatch.setattr(be.shutil, "which", lambda n: "C:/nodejs/npm.cmd" if n == "npm" else None)
    monkeypatch.setattr(be, "node_modules_ready", lambda repo: False)

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return SimpleNamespace(returncode=1, stdout="", stderr="boom")

    res = be.ensure_node_modules(tmp_path, allow_npm=True, run=fake_run)
    assert calls and str(calls[0][0]).lower().endswith("npm.cmd")
    assert calls[0][1] == "install"
    assert res["ok"] is False


def test_current_install_dir_electron_layout(tmp_path, monkeypatch):
    from phonectl import client_update as cu, platforms as pl

    monkeypatch.setattr(pl, "is_frozen", lambda: True)
    sidecar = tmp_path / "resources" / "bin" / "phonectl.exe"
    sidecar.parent.mkdir(parents=True)
    sidecar.write_bytes(b"x")
    monkeypatch.setattr(cu.sys, "executable", str(sidecar))
    monkeypatch.delenv("PHONECTL_INSTALL_DIR", raising=False)
    assert cu.current_install_dir() == tmp_path
    # 非 Electron 布局（裸 onedir）仍返回 exe 所在目录
    bare = tmp_path / "bare" / "phonectl.exe"
    bare.parent.mkdir()
    bare.write_bytes(b"x")
    monkeypatch.setattr(cu.sys, "executable", str(bare))
    assert cu.current_install_dir() == tmp_path / "bare"
    # env 覆盖优先
    monkeypatch.setenv("PHONECTL_INSTALL_DIR", str(tmp_path / "custom"))
    assert cu.current_install_dir() == (tmp_path / "custom").resolve()


def test_apply_update_win_uses_install_root_for_electron_layout(tmp_path, monkeypatch):
    from phonectl import client_update as cu, platforms as pl

    install = tmp_path / "PhoneCtl"
    sidecar = install / "resources" / "bin" / "phonectl.exe"
    sidecar.parent.mkdir(parents=True)
    sidecar.write_bytes(b"x")
    monkeypatch.setattr(pl, "is_frozen", lambda: True)
    monkeypatch.setattr(cu.sys, "executable", str(sidecar))
    monkeypatch.delenv("PHONECTL_INSTALL_DIR", raising=False)
    pkg = _write_zip(tmp_path / "PhoneCtl-0.1.0-win-x64.zip", {"PhoneCtl.exe": b"MZ"})
    res = cu.apply_update_win(pkg, data_dir=tmp_path / "data", spawn=lambda cmd: SimpleNamespace(pid=7))
    assert res["target"] == str(install.resolve())
    assert "resources" not in Path(res["target"]).name


def test_verify_zip_layout_reports_missing(tmp_path):
    bw = _load("phonectl_build_win_layout", "packaging/desktop/build_win.py")
    z = _write_zip(tmp_path / "PhoneCtl-0.1.0-win-x64.zip", {"PhoneCtl.exe": b"x"})
    problems = bw.verify_zip_layout(z)
    assert any("resources/bin/phonectl.exe" in p for p in problems)
    assert any("README.txt" in p for p in problems)
    members = {m: b"x" for m in bw.WIN_REQUIRED_MEMBERS}
    ok = _write_zip(tmp_path / "ok.zip", members)
    assert bw.verify_zip_layout(ok) == []
    # 带顶层目录的 electron-builder 布局也算通过
    nested = _write_zip(tmp_path / "nested.zip", {f"PhoneCtl-0.1.0-win-x64/{k}": v for k, v in members.items()})
    assert bw.verify_zip_layout(nested) == []


def test_add_readme_to_zip_idempotent(tmp_path):
    bw = _load("phonectl_build_win_readme", "packaging/desktop/build_win.py")
    z = _write_zip(tmp_path / "a.zip", {"PhoneCtl.exe": b"MZ", "resources/bin/phonectl.exe": b"MZ"})
    bw.add_readme_to_zip(z, bw.win_readme("0.1.0"))
    bw.add_readme_to_zip(z, bw.win_readme("0.1.0"))
    with zipfile.ZipFile(z) as zf:
        names = zf.namelist()
        assert names.count("README.txt") == 1
        assert "PhoneCtl.exe" in names and "resources/bin/phonectl.exe" in names
        text = zf.read("README.txt").decode("utf-8")
    assert "SmartScreen" in text and "0.1.0" in text and "iPhone" in text


def test_windows_doctor_marks_ios_unsupported(monkeypatch, tmp_path):
    from phonectl import doctor, client_deps

    monkeypatch.setattr(doctor, "_is_mac", lambda: False)
    monkeypatch.setattr(doctor, "_is_win", lambda: True)
    cfg = SimpleNamespace(data_root=tmp_path, iphone_use_dir=tmp_path / "nope",
                          vision_url="", iphone_use="")
    doc = doctor.collect_checks(cfg, probe_wda=False, probe_vision=False)
    by = {c["name"]: c for c in doc["checks"]}
    assert by["ios_xcrun"]["supported"] is False
    assert by["coredevice"]["supported"] is False
    assert "Windows 暂不支持 iPhone" in by["coredevice"]["detail"]
    # 安装提示按平台走 winget（macOS 文案保持 brew）
    assert doctor._install_hint("winget x", "brew y") == "winget x"
    monkeypatch.setattr(doctor, "_is_win", lambda: False)
    assert doctor._install_hint("winget x", "brew y") == "brew y"
    res = client_deps.install(platform="win32")
    assert res["ok"] is True and any("内置" in n for n in res["notes"])


def test_main_js_windows_polish():
    t = (REPO / "packaging" / "desktop" / "electron" / "main.js").read_text(encoding="utf-8")
    assert "PHONECTL_INSTALL_DIR" in t
    assert "setAppUserModelId" in t
    assert "process.platform === 'win32'" in t and "退出 PhoneCtl" in t


def test_coredevice_args_skipped_when_pmd3_missing():
    ba = _load("phonectl_build_app_cd", "packaging/desktop/build_app.py")
    args = ba.coredevice_args(has_pmd3=False)
    assert "--collect-submodules" not in args
    assert "pymobiledevice3" in args and "--exclude-module" in args
    args2 = ba.coredevice_args(has_pmd3=True)
    assert "pymobiledevice3.__main__" in args2 and "--collect-submodules" in args2


def test_windows_ps_scripts_exist_and_ascii():
    for rel in ("scripts/ci-windows.ps1", "scripts/build-win.ps1"):
        p = REPO / rel
        assert p.is_file(), rel
        raw = p.read_bytes()
        # PowerShell 5 读无 BOM 的非 ASCII 会乱码：脚本保持纯 ASCII
        raw.decode("ascii")
        text = raw.decode("ascii")
        assert "pytest" in text or "client-smoke" in text
    ci = (REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "windows-latest" in ci
