from __future__ import annotations

import json

from phonectl import client_deps
from phonectl.cli import main


class _R:
    def __init__(self, rc: int = 0):
        self.returncode = rc
        self.stdout = ""
        self.stderr = ""


def test_install_deps_plan_only_without_yes():
    calls: list[list[str]] = []
    res = client_deps.install(["adb", "ffmpeg"], yes=False, runner=lambda cmd: calls.append(list(cmd)),
                              which=lambda name: "/opt/homebrew/bin/brew", platform="darwin")
    assert res["ok"] is True and res["brew"] == "/opt/homebrew/bin/brew"
    assert calls == []  # 没 --yes 不执行
    assert [s["name"] for s in res["steps"]] == ["adb", "ffmpeg"]
    assert any("--yes" in n for n in res["notes"])
    assert res["steps"][0]["cmd"].startswith("/opt/homebrew/bin/brew install --cask android-platform-tools")
    assert res["steps"][1]["cmd"].endswith("install ffmpeg")
    assert all(s["ran"] is False for s in res["steps"])


def test_install_deps_executes_with_yes_and_reports_failure():
    calls: list[list[str]] = []

    def runner(cmd):
        calls.append(list(cmd))
        return _R(0 if "ffmpeg" in cmd else 1)

    res = client_deps.install(["adb", "ffmpeg"], yes=True, runner=runner,
                              which=lambda name: "/usr/local/bin/brew", platform="darwin")
    assert len(calls) == 2 and all(c[0] == "/usr/local/bin/brew" for c in calls)
    by = {s["name"]: s for s in res["steps"]}
    assert by["adb"]["ran"] is True and by["adb"]["rc"] == 1
    assert by["ffmpeg"]["rc"] == 0
    assert res["ok"] is False  # 有一个失败就整体非 0


def test_install_deps_without_brew_returns_2_with_urls():
    res = client_deps.install(yes=True, runner=lambda cmd: _R(0), which=lambda name: None, platform="darwin")
    assert res["ok"] is False and res["brew"] == ""
    assert {u["name"] for u in res["urls"]} == {"adb", "ffmpeg"}
    assert all(u["url"].startswith("https://") for u in res["urls"])


def test_install_deps_non_macos_not_supported():
    # Windows 客户端已内置 adb/ffmpeg/node → 直接 ok（无需安装）
    res_win = client_deps.install(yes=True, runner=lambda cmd: _R(0), which=lambda name: "/usr/bin/brew", platform="win32")
    assert res_win["ok"] is True and res_win["steps"] == []
    assert any("内置" in n for n in res_win["notes"])
    # 其它平台仍不支持
    res = client_deps.install(yes=True, runner=lambda cmd: _R(0), which=lambda name: "/usr/bin/brew", platform="linux")
    assert res["ok"] is False and res["steps"] == []
    assert any("只支持 macOS / Windows" in n for n in res["notes"])


def test_install_deps_unknown_tool():
    res = client_deps.install(["bogus"], yes=False, runner=lambda cmd: _R(0),
                              which=lambda name: "/opt/homebrew/bin/brew", platform="darwin")
    assert res["ok"] is False and any("未知依赖" in n for n in res["notes"])


def test_install_deps_cli_json(monkeypatch, capsys):
    monkeypatch.setattr(client_deps, "install", lambda only, yes=False: {
        "ok": True, "platform": "darwin", "brew": "/opt/homebrew/bin/brew",
        "steps": [{"name": "adb", "cmd": "/opt/homebrew/bin/brew install --cask android-platform-tools",
                   "ran": False, "rc": None}],
        "notes": [], "urls": []})
    rc = main(["client", "install-deps", "--only", "adb", "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True and out["steps"][0]["name"] == "adb"


def test_install_deps_cli_no_brew_returns_2(monkeypatch, capsys):
    monkeypatch.setattr(client_deps, "install", lambda only, yes=False: {
        "ok": False, "platform": "darwin", "brew": "", "steps": [], "notes": ["未找到 Homebrew"],
        "urls": [{"name": "adb", "label": "Android Platform-Tools (adb)", "url": "https://developer.android.com/tools/releases/platform-tools"}]})
    rc = main(["client", "install-deps"])
    assert rc == 2
    out = capsys.readouterr().out
    assert "未找到 Homebrew" in out and "developer.android.com" in out
