from __future__ import annotations

import json
import sys

import pytest
from pathlib import Path

from phonectl import bins, doctor
from phonectl.cli import main
from phonectl.config import Config

REQUIRED_NAMES = {"python", "data_dir_writable"}
TOOL_NAMES = {"android_adb", "ffmpeg", "node"}
PLATFORM_NAMES = {"ios_xcrun", "xcodebuild", "iphone_use", "wda"}
OTHER_NAMES = {"scrcpy_server", "vision", "bundled_assets", "client_mode"}


def _cfg(tmp_path: Path) -> Config:
    return Config(data_root=tmp_path / "data", templates_dir=tmp_path / "t", profiles_dir=tmp_path / "p")


def test_doctor_checks_shape(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("PHONECTL_WDA_URL", "http://127.0.0.1:9")
    res = doctor.collect_checks(_cfg(tmp_path), vision_url="", probe_wda=True)
    names = {c["name"] for c in res["checks"]}
    assert REQUIRED_NAMES | TOOL_NAMES | PLATFORM_NAMES | OTHER_NAMES <= names
    for c in res["checks"]:
        assert set(c) >= {"name", "ok", "required", "detail", "hint", "supported", "label"}
        assert isinstance(c["ok"], bool) and isinstance(c["supported"], bool)
    assert res["ok"] is True  # 必需项（python、数据目录可写）在测试环境必然通过
    assert "summary" in res and "missing" in res["summary"]
    assert res["summary"]["platform"] == sys.platform


def test_doctor_hint_for_missing_adb_and_ffmpeg(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("PHONECTL_WDA_URL", "http://127.0.0.1:9")
    monkeypatch.setattr(bins, "resolve", lambda name: None)
    res = doctor.collect_checks(_cfg(tmp_path), probe_wda=False)
    by = {c["name"]: c for c in res["checks"]}
    assert by["android_adb"]["ok"] is False and ("brew install" in by["android_adb"]["hint"] or "winget" in by["android_adb"]["hint"])
    assert by["ffmpeg"]["ok"] is False and by["ffmpeg"]["hint"] in ("brew install ffmpeg", "winget install -e --id Gyan.FFmpeg")
    assert by["android_adb"]["required"] is False  # 缺工具只是告警，不算必需项失败
    assert res["ok"] is True


def test_doctor_bundled_tool_detail_is_labelled(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("PHONECTL_WDA_URL", "http://127.0.0.1:9")
    fake = tmp_path / "meipass" / "assets" / "bin"
    fake.mkdir(parents=True)
    adb = fake / ("adb.exe" if sys.platform == "win32" else "adb")
    adb.write_text("#!/bin/sh\n")
    adb.chmod(0o755)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / "meipass"), raising=False)
    monkeypatch.setattr(bins, "version_of", lambda name, **kw: "37.0.4")
    res = doctor.collect_checks(_cfg(tmp_path), probe_wda=False)
    by = {c["name"]: c for c in res["checks"]}
    assert by["android_adb"]["ok"] is True and "内置 adb 37.0.4" in by["android_adb"]["detail"]
    assert by["android_adb"]["hint"] == ""
    assert by["bundled_assets"]["ok"] is False  # MEIPASS 里没有 web/index.html（此处只造了 assets/bin）


def test_doctor_scrcpy_server_found_in_repo_bundle(tmp_path: Path):
    res = doctor.collect_checks(_cfg(tmp_path), probe_wda=False)
    by = {c["name"]: c for c in res["checks"]}
    assert by["scrcpy_server"]["ok"] is True
    assert "scrcpy-server" in by["scrcpy_server"]["detail"]


def test_doctor_non_mac_marks_ios_unsupported(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(doctor, "_is_mac", lambda: False)
    res = doctor.collect_checks(_cfg(tmp_path), probe_wda=False)
    by = {c["name"]: c for c in res["checks"]}
    for n in ("ios_xcrun", "xcodebuild", "iphone_use", "wda"):
        assert by[n]["supported"] is False, n
        assert "仅 macOS" in by[n]["detail"]
    assert "ios_xcrun" in res["summary"]["unsupported"]


def test_doctor_client_mode_and_bundled_assets_in_frozen(tmp_path: Path, monkeypatch):
    meipass = tmp_path / "meipass"
    (meipass / "web").mkdir(parents=True)
    (meipass / "web" / "index.html").write_text("<html>", encoding="utf-8")
    monkeypatch.setattr(sys, "_MEIPASS", str(meipass), raising=False)
    res = doctor.collect_checks(_cfg(tmp_path), probe_wda=False)
    by = {c["name"]: c for c in res["checks"]}
    assert by["bundled_assets"]["ok"] is True and "已内置" in by["bundled_assets"]["detail"]
    assert "打包运行时" in by["client_mode"]["detail"]
    assert res["summary"]["frozen"] is True


def test_setup_uses_doctor_checks(tmp_path: Path, monkeypatch, capsys):
    monkeypatch.delenv("PHONECTL_TOKEN", raising=False)
    monkeypatch.setenv("PHONECTL_WDA_URL", "http://127.0.0.1:9")
    rc = main(["setup", "--non-interactive", "--check", "--data-dir", str(tmp_path / "d"), "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    names = {c["name"] for c in out["checks"]}
    assert {"python", "data_dir_writable", "android_adb", "ffmpeg", "scrcpy_server",
            "bundled_assets", "client_mode", "ios_xcrun", "wda", "vision"} <= names


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS Finder PATH 无 node 的回退查找")
def test_find_node_when_path_missing(monkeypatch, tmp_path):
    """Finder 启动的 app PATH 只有 /usr/bin:/bin：_find_node 要能兜底找到 node（homebrew/nvm/volta）。"""
    from phonectl import doctor

    monkeypatch.setattr(doctor.shutil, "which", lambda name: None)
    p = doctor._find_node()
    assert p and Path(p).name == "node" and Path(p).is_file()
    d = doctor.collect_checks(_cfg(tmp_path), probe_wda=False, probe_vision=False)
    node = next(c for c in d["checks"] if c["name"] == "node")
    assert node["ok"] is True and node["detail"].endswith("node")
