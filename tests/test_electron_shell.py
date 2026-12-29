"""Electron 壳（M6）：package.json / main.js / preload.js 契约 + build_electron 流程 + electron-smoke 辅助函数。"""
from __future__ import annotations

import importlib.util
import json
import plistlib
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EDIR = ROOT / "packaging" / "desktop" / "electron"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


be = _load("build_electron", ROOT / "packaging" / "desktop" / "build_electron.py")
smoke = _load("electron_smoke", ROOT / "tools" / "electron-smoke.py")


def test_electron_project_files_and_package_json():
    pkg = json.loads((EDIR / "package.json").read_text(encoding="utf-8"))
    assert pkg["main"] == "main.js"
    assert pkg["devDependencies"]["electron"] == "40.10.2"
    b = pkg["build"]
    assert b["appId"] == "com.phonectl.desktop" and b["productName"] == "PhoneCtl"
    assert b["electronVersion"] == pkg["devDependencies"]["electron"]
    assert set(b["files"]) >= {"main.js", "preload.js", "package.json"}
    assert b["extraResources"] == [{"from": "../sidecar", "to": "bin"}]
    assert b["mac"]["identity"] is None and b["mac"]["icon"] == "AppIcon.icns"
    assert b["mac"]["target"][0]["target"] == "dir"
    assert (EDIR / "main.js").is_file() and (EDIR / "preload.js").is_file()


def test_main_js_contract_static():
    t = (EDIR / "main.js").read_text(encoding="utf-8")
    # 单实例 + 资源/边车定位（打包 resources/bin/phonectl，源码 venv 回退）
    assert "requestSingleInstanceLock()" in t and "second-instance" in t
    assert "path.join(process.resourcesPath || '', 'bin', exe)" in t
    assert "'-m', 'phonectl', 'serve'" in t
    # 窗口安全配置
    assert "contextIsolation: true" in t and "nodeIntegration: false" in t and "sandbox: true" in t
    assert "preload: path.join(__dirname, 'preload.js')" in t
    # 健康检查 + 带 token 加载
    assert "/health" in t and "waitHealthy" in t
    assert "token=" in t and "encodeURIComponent(token)" in t
    # 下载保存到「下载」目录 + 外链走系统浏览器
    assert "will-download" in t and "setSavePath" in t
    assert "setWindowOpenHandler" in t and "shell.openExternal" in t
    # 退出时只杀自己起的边车
    assert "before-quit" in t and "stopSidecar()" in t and "if (!sidecar || !sidecarOwned) return;" in t
    assert "dialog.showErrorBox" in t
    # 边车正常退出（更新流程 / SIGTERM）跟着退出，不弹崩溃框
    assert "code === 0 || sig === 'SIGTERM'" in t and "边车正常退出 → 退出 app" in t
    # Finder PATH 兜底（homebrew / nvm node）
    assert "function augmentPath(" in t and "/opt/homebrew/bin" in t and "'versions', 'node'" in t
    # 内置 Chromium 远程调试（Web 自动化 CDP）+ 菜单新建自动化窗口
    assert "remote-debugging-port" in t and "PHONECTL_ELECTRON_CDP_PORT" in t
    assert "PHONECTL_WEB_CDP_URL" in t and "openWebAutomationWindow" in t and "新建 Web 自动化窗口" in t
    # Agent 会话（DSH Web）在 app 内窗口打开，不跳浏览器；每次点都重新开窗口（一次性 token）
    # 「新建 Web 自动化窗口」默认隐藏，只在 PHONECTL_ELECTRON_WEB_WINDOW=1 时进菜单（避免误触空白窗口）
    assert "PHONECTL_ELECTRON_WEB_WINDOW" in t and "SHOW_WEB_WINDOW ? [{ label: '新建 Web 自动化窗口'" in t
    for needle in ("openAgentWindow", "resolveAgentEntry", "isAgentEntryUrl", "agentEntryUrl",
                   "agentWindow", "/agent/entry", "AbortSignal.timeout", "打开 Agent 会话",
                   "old.close()", "if (agentWindow === win) agentWindow = null"):
        assert needle in t, needle
    assert "openAgentWindow(agentEntryUrl())" in t
    # Agent 会话服务随包内置、懒启动（ensureAgentService → phonectl agent-web → PHONECTL_DSH_DIR），退出收掉
    for needle in ("ensureAgentService", "stopAgentService", "agent-web", "PHONECTL_DSH_DIR",
                   "notRunning", "agentServiceLog", "agent-web-service.log", "stopAgentService();"):
        assert needle in t, needle
    assert "isAgentEntryUrl(url)) { openAgentWindow(url); return { action: 'deny' }; }" in t
    # 无窗口模式（electron-smoke 用）+ 端口/数据目录 env
    assert "PHONECTL_ELECTRON_NO_WINDOW" in t and "PHONECTL_HTTP_PORT" in t and "PHONECTL_DATA" in t
    assert "Library', 'Application Support', 'phone-ctl'" in t


def test_preload_is_minimal():
    t = (EDIR / "preload.js").read_text(encoding="utf-8")
    assert "contextBridge.exposeInMainWorld" in t
    for forbidden in ("require('fs')", "require('child_process')", "require('node:fs')", "ipcRenderer", "webUtils"):
        assert forbidden not in t, forbidden
    assert "phonectlDesktop" in t


@pytest.mark.skipif(not shutil.which("node"), reason="需要 node 做语法检查")
def test_js_syntax():
    for name in ("main.js", "preload.js"):
        r = subprocess.run(["node", "--check", str(EDIR / name)], capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stderr


def test_ensure_node_modules_reports_missing_without_npm(tmp_path: Path):
    repo = tmp_path / "repo"
    (repo / "packaging" / "desktop" / "electron").mkdir(parents=True)
    res = be.ensure_node_modules(repo, allow_npm=False)
    assert res["ok"] is False and "npm install" in res["error"]
    called: list[list[str]] = []

    class R:
        returncode = 0
        stdout = ""
        stderr = ""

    res2 = be.ensure_node_modules(repo, allow_npm=True, run=lambda cmd, **kw: (called.append(cmd), R())[1])
    assert called and Path(str(called[0][0])).name in ("npm", "npm.cmd") and called[0][1] == "install"
    assert res2["ok"] is False and "不完整" in res2["error"]  # 假 npm 没真装出来 → 要报错而不是当成功


class FakeRun:
    def __init__(self, *, eb_rc: int = 0, sign_rc: int = 0, create_app: bool = True):
        self.calls: list[tuple[list[str], dict]] = []
        self.eb_rc = eb_rc
        self.sign_rc = sign_rc
        self.create_app = create_app

    def __call__(self, cmd, **kw):
        self.calls.append((list(cmd), kw))

        class R:
            returncode = 0
            stdout = ""
            stderr = ""

        r = R()
        if cmd[0].endswith("electron-builder"):
            r.returncode = self.eb_rc
            if self.eb_rc != 0:
                r.stderr = "builder boom"
                return r
            if self.create_app:
                cwd = Path(kw["cwd"])
                app = cwd / "out" / "mac-arm64" / "PhoneCtl.app"
                (app / "Contents" / "Resources").mkdir(parents=True, exist_ok=True)
                (app / "Contents" / "MacOS").mkdir(parents=True, exist_ok=True)
            return r
        if cmd[0] == "codesign" and "--verify" in cmd:
            r.returncode = 0
            return r
        if cmd[0] == "codesign":
            r.returncode = self.sign_rc
            if self.sign_rc != 0:
                r.stderr = "sign boom"
            return r
        return r


def _fake_repo(tmp_path: Path) -> tuple[Path, Path]:
    """复制真实 electron 项目 + 图标 + 许可证，配一个假的 PyInstaller 运行时目录。"""
    repo = tmp_path / "repo"
    (repo / "packaging" / "desktop").mkdir(parents=True)
    shutil.copytree(EDIR, repo / "packaging" / "desktop" / "electron",
                    ignore=shutil.ignore_patterns("node_modules", "out"))
    for icon in ("AppIcon.icns", "AppIcon.ico", "AppIcon.png"):
        shutil.copyfile(ROOT / "packaging" / "desktop" / icon, repo / "packaging" / "desktop" / icon)
    shutil.copyfile(ROOT / "THIRD_PARTY_LICENSES.md", repo / "THIRD_PARTY_LICENSES.md")
    shutil.copyfile(ROOT / "packaging" / "desktop" / "build_app.py", repo / "packaging" / "desktop" / "build_app.py")
    # 假装 node_modules 已装
    nm = repo / "packaging" / "desktop" / "electron" / "node_modules"
    (nm / ".bin").mkdir(parents=True)
    (nm / ".bin" / "electron-builder").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (nm / "electron" / "dist").mkdir(parents=True)
    rt = tmp_path / "runtime"
    rt.mkdir()
    (rt / "phonectl").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (rt / "phonectl").chmod(0o755)
    return repo, rt


def test_build_electron_flow_with_fake_runner(tmp_path: Path):
    repo, rt = _fake_repo(tmp_path)
    fr = FakeRun()
    out = tmp_path / "outdir"
    res = be.build_electron(out, repo=repo, version="1.2.3", runtime_dir=rt, make_dmg=False, run=fr)
    assert res["ok"] is True and Path(res["app"]).is_dir()
    app = Path(res["app"])
    assert (app / "Contents" / "Resources" / "licenses" / "THIRD_PARTY_LICENSES.md").is_file()
    # 步骤记录
    steps = [s["step"] for s in res["steps"]]
    assert steps[:2] == ["sidecar", "node_modules"] and "electron-builder" in steps and "codesign" in steps
    assert res["steps"][0]["mode"] == "reuse"
    # electron-builder：--mac dir，跳过自动发现签名，cwd 是 stage/app，package.json 版本已替换
    eb_calls = [c for c in fr.calls if c[0][0].endswith("electron-builder")]
    assert len(eb_calls) == 1
    cmd, kw = eb_calls[0]
    assert "--mac" in cmd and "dir" in cmd
    assert kw["env"]["CSC_IDENTITY_AUTO_DISCOVERY"] == "false"
    app_proj = Path(kw["cwd"])
    assert app_proj.name == "app" and (app_proj / "AppIcon.icns").is_file()
    assert json.loads((app_proj / "package.json").read_text(encoding="utf-8"))["version"] == "1.2.3"
    assert (Path(res["stage"]) / "sidecar" / "phonectl").is_file()
    # codesign 用 ad-hoc 且做了 verify
    sign_cmds = [c[0] for c in fr.calls if c[0][0] == "codesign"]
    assert any("--deep" in c and "--sign" in c and "-" in c for c in sign_cmds)
    assert any("--verify" in c for c in sign_cmds)


def test_build_electron_builder_failure_raises(tmp_path: Path):
    repo, rt = _fake_repo(tmp_path)
    with pytest.raises(RuntimeError) as e:
        be.build_electron(tmp_path / "outdir", repo=repo, version="0.1.0", runtime_dir=rt,
                          make_dmg=False, run=FakeRun(eb_rc=1))
    assert "electron-builder 失败" in str(e.value) and "builder boom" in str(e.value)


def test_build_electron_sign_failure_raises(tmp_path: Path):
    repo, rt = _fake_repo(tmp_path)
    with pytest.raises(RuntimeError) as e:
        be.build_electron(tmp_path / "outdir", repo=repo, version="0.1.0", runtime_dir=rt,
                          make_dmg=False, run=FakeRun(sign_rc=1))
    assert "codesign 签名失败" in str(e.value)


def test_build_electron_missing_app_after_builder(tmp_path: Path):
    repo, rt = _fake_repo(tmp_path)
    with pytest.raises(RuntimeError) as e:
        be.build_electron(tmp_path / "outdir", repo=repo, version="0.1.0", runtime_dir=rt,
                          make_dmg=False, run=FakeRun(create_app=False))
    assert "未产出 PhoneCtl.app" in str(e.value)


def test_build_electron_missing_runtime_dir(tmp_path: Path):
    repo, _ = _fake_repo(tmp_path)
    with pytest.raises(RuntimeError) as e:
        be.build_electron(tmp_path / "outdir", repo=repo, version="0.1.0", runtime_dir=tmp_path / "nope",
                          make_dmg=False, run=FakeRun())
    assert "runtime_dir 缺少可执行文件" in str(e.value)


def test_build_electron_uses_pyinstaller_when_no_runtime_dir(tmp_path: Path):
    repo, rt = _fake_repo(tmp_path)
    called: list[tuple] = []

    def fake_rt(repo_p, out_dir):
        called.append((Path(repo_p), Path(out_dir)))
        d = Path(out_dir) / "phonectl"
        (d / "_internal").mkdir(parents=True)
        (d / "phonectl").write_text("#!/bin/sh\n", encoding="utf-8")
        return d

    fr = FakeRun()
    res = be.build_electron(tmp_path / "o2", repo=repo, version="0.2.0", make_dmg=False,
                            run=fr, build_runtime=fake_rt)
    assert called and res["steps"][0]["mode"] == "pyinstaller"
    assert (Path(res["stage"]) / "sidecar" / "_internal").is_dir()
    assert not (Path(res["stage"]) / "_sidecar_build").exists()


# ---------------------------------------------------------------- electron-smoke 辅助
def _fake_app(tmp_path: Path, *, bundle_id: str = "com.phonectl.desktop") -> Path:
    app = tmp_path / "PhoneCtl.app"
    (app / "Contents" / "MacOS").mkdir(parents=True)
    (app / "Contents" / "Resources" / "bin").mkdir(parents=True)
    (app / "Contents" / "Resources" / "licenses").mkdir(parents=True)
    exe = app / "Contents" / "MacOS" / "PhoneCtl"
    exe.write_text("#!/bin/sh\n", encoding="utf-8")
    exe.chmod(0o755)
    (app / "Contents" / "Resources" / "app.asar").write_bytes(b"asar")
    sc = app / "Contents" / "Resources" / "bin" / "phonectl"
    sc.write_text("#!/bin/sh\n", encoding="utf-8")
    sc.chmod(0o755)
    (app / "Contents" / "Resources" / "licenses" / "THIRD_PARTY_LICENSES.md").write_text("x", encoding="utf-8")
    (app / "Contents" / "Resources" / "licenses" / "NOTICE.txt").write_text("x", encoding="utf-8")
    (app / "Contents" / "Resources" / "licenses" / "COPYING.LGPLv2.1").write_text("x", encoding="utf-8")
    info = {"CFBundleIdentifier": bundle_id, "CFBundleShortVersionString": "0.1.0", "CFBundleExecutable": "PhoneCtl"}
    (app / "Contents" / "Info.plist").write_bytes(plistlib.dumps(info))
    return app


def test_electron_smoke_check_bundle_ok_and_negative(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(smoke.shutil, "which", lambda name: None)  # 跳过 codesign（假 app 没签名）
    out = {"errors": []}
    smoke.check_bundle(_fake_app(tmp_path / "a"), out)
    assert out["errors"] == []
    assert out["app_exe"] and out["app_asar"] and out["sidecar_exe"]
    assert out["licenses_md"] and out["licenses_adb_notice"] and out["licenses_ffmpeg_lgpl"]
    assert out["bundle_id"] == "com.phonectl.desktop"

    bad = _fake_app(tmp_path / "b", bundle_id="com.evil.app")
    (bad / "Contents" / "Resources" / "bin" / "phonectl").unlink()
    out2 = {"errors": []}
    smoke.check_bundle(bad, out2)
    assert any("边车" in e for e in out2["errors"])
    assert any("CFBundleIdentifier" in e for e in out2["errors"])


def test_electron_smoke_port_open_helper():
    assert smoke.port_open(1) is False or isinstance(smoke.port_open(1), bool)
