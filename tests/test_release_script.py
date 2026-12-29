from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "release.sh"

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="release.sh 打包流程仅在 macOS 验证")

_spec = importlib.util.spec_from_file_location("release_manifest", ROOT / "tools" / "release_manifest.py")
assert _spec and _spec.loader
relman = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(relman)


def _run(*args: str, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True, timeout=timeout, cwd=str(ROOT))


def test_release_script_syntax_help_and_errors():
    syn = subprocess.run(["bash", "-n", str(SCRIPT)], capture_output=True, text=True)
    assert syn.returncode == 0, syn.stderr
    assert _run("--help").returncode == 0
    # 版本号格式
    r = _run("--version", "1.2", "--dry-run")
    assert r.returncode == 2 and "X.Y.Z" in r.stderr
    # --apk 缺 --ws-url
    r = _run("--apk", "--dry-run")
    assert r.returncode == 2 and "--ws-url" in r.stderr
    # 未知参数
    r = _run("--nope")
    assert r.returncode == 2 and "未知参数" in r.stderr
    # --notarize 缺凭据
    r = _run("--notarize", "--dry-run")
    assert r.returncode == 2 and "keychain-profile" in r.stderr


def test_release_script_dry_run_plan(tmp_path: Path):
    dry_out = tmp_path / "dry-release"
    r = _run("--dry-run", "--out", str(dry_out), "--version", "0.1.0", "--apk",
             "--ws-url", "ws://10.0.0.5:8840/agent/v2/ws",
             "--app-id", "com.example.agent", "--notes", "内测版")
    assert r.returncode == 0, r.stderr
    out = r.stdout
    assert "scripts/ci.sh" in out                       # 门禁
    assert "packaging/desktop/build_electron.py" in out and "--sign-identity -" in out  # 默认 Electron 壳
    assert "packaging/android/make_variant.py" in out and "--release" in out
    assert "--version-code 100" in out                  # 0.1.0 → 100
    assert "tools/docs-site/build.py" in out
    assert "release-manifest.json" in out and "SHA256SUMS" in out
    assert "git tag -a v0.1.0" in out
    # dry-run 不应创建输出目录/写任何文件
    assert not dry_out.exists(), "dry-run 不应该写文件"


def test_release_manifest_shapes_and_upgrade_check(tmp_path: Path):
    out = tmp_path / "v0.9.0"
    out.mkdir()
    (out / "PhoneCtl-0.9.0.dmg").write_bytes(b"fake-dmg-bytes")
    (out / "com.example.agent-0.9.0-release.apk").write_bytes(b"fake-apk")
    (out / "docs-site").mkdir()
    (out / "docs-site" / "index.html").write_text("hi", encoding="utf-8")

    from phonectl import upgrade

    m = relman.build_manifest(out, "0.9.0", notes="测试发布")
    assert m["latest"] == "0.9.0" and m["notes"] == "测试发布"
    assert set(m["downloads"]) == {f"darwin-{relman.platform.machine().lower()}", "android"}
    dmg = m["downloads"][f"darwin-{relman.platform.machine().lower()}"]
    assert dmg["url"].startswith("file://") and dmg["size"] == len(b"fake-dmg-bytes")
    assert len(dmg["sha256"]) == 64
    assert (out / "SHA256SUMS").read_text(encoding="utf-8").count("\n") >= 2
    assert "PhoneCtl-0.9.0.dmg" in (out / "SHA256SUMS").read_text(encoding="utf-8")

    # phonectl upgrade 能读、能比对、能拿到本平台产物
    loaded = upgrade.load_manifest(str(out / "release-manifest.json"))
    chk = upgrade.check_update(loaded, current="0.1.0")
    assert chk["ok"] and chk["update_available"] and chk["latest"] == "0.9.0"
    assert chk["artifact"] and chk["artifact"]["sha256"] == dmg["sha256"]
    chk_same = upgrade.check_update(loaded, current="0.9.0")
    assert chk_same["up_to_date"] and not chk_same["update_available"]

    # --url-base 只换前缀；min_version 透传
    m2 = relman.build_manifest(out, "0.9.0", url_base="https://dl.example.com/phonectl/v0.9.0/",
                               min_version="0.1.0")
    assert all(v["url"].startswith("https://dl.example.com/phonectl/v0.9.0/") for v in m2["downloads"].values())
    assert json.loads((out / "release-manifest.json").read_text(encoding="utf-8"))["min_version"] == "0.1.0"


def test_release_cli_writes_files(tmp_path: Path):
    out = tmp_path / "rel"
    out.mkdir()
    (out / "PhoneCtl-1.0.0.dmg").write_bytes(b"x" * 10)
    r = subprocess.run([sys.executable, str(ROOT / "tools" / "release_manifest.py"),
                        "--out", str(out), "--version", "1.0.0", "--notes", "n", "--json"],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert (out / "release-manifest.json").is_file() and (out / "SHA256SUMS").is_file()
    assert "downloads[" in r.stdout


def test_release_script_client_preset_dry_run(tmp_path: Path):
    """--client（默认 Electron 窗口壳）：自动校验内置二进制 + client-smoke + electron-smoke（dry-run 不写文件）。"""
    out = tmp_path / "client-release"
    r = _run("--client", "--dry-run", "--out", str(out), "--version", "0.1.0", "--no-tag")
    assert r.returncode == 0, r.stderr
    assert "client-smoke: 跑" in r.stdout
    assert "fetch_bins.py --verify" in r.stdout and "fetch_bins.py --fetch" in r.stdout
    assert "packaging/desktop/build_electron.py" in r.stdout
    assert "--runtime-dir" not in r.stdout  # 强客户端不复用旧运行时
    assert "build_app.py" not in r.stdout   # 默认不再用原生启动器壳
    assert not out.exists()
    # 真实运行时打印内置汇总（web/scrcpy/adb/ffmpeg + client-smoke ok）且失败即中止；Electron 壳再跑 electron-smoke
    script = SCRIPT.read_text(encoding="utf-8")
    for label in ("web 资源已内置", "scrcpy 已内置", "adb 已内置", "ffmpeg(LGPL) 已内置", "client-smoke ok"):
        assert label in script, label
    assert ".client-smoke.json" in script and "client-smoke 失败" in script
    assert "tools/electron-smoke.py" in script and "_electron_stage" in script and "Electron 打包中间目录" in script


def test_release_script_native_shell_flag(tmp_path: Path):
    """--native 切回原生启动器 + 浏览器（build_app.py --standalone）。"""
    out = tmp_path / "native-release"
    r = _run("--client", "--native", "--dry-run", "--out", str(out), "--version", "0.1.0", "--no-tag")
    assert r.returncode == 0, r.stderr
    assert "packaging/desktop/build_app.py" in r.stdout and "--standalone" in r.stdout
    assert "build_electron.py" not in r.stdout


def test_release_script_electron_conflicts():
    # Electron 壳 + 旧壳版启动器互斥
    r = _run("--shell", "--dry-run")
    assert r.returncode == 2 and "互斥" in r.stderr
    # Electron 壳未验证公证：带凭据也明确拒绝而不是假装公证
    r2 = _run("--notarize", "--keychain-profile", "AC", "--dry-run")
    assert r2.returncode == 2 and "Electron" in r2.stderr and "公证" in r2.stderr


def test_release_doc_present_and_in_site_nav():
    doc = ROOT / "docs" / "release.md"
    assert doc.is_file() and "scripts/release.sh" in doc.read_text(encoding="utf-8")
    spec = importlib.util.spec_from_file_location("docs_site_build", ROOT / "tools" / "docs-site" / "build.py")
    assert spec and spec.loader
    site = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(site)
    hrefs = [h for _g, items in site.GROUPS for _k, h in items]
    assert "release.html" in hrefs


def test_release_script_win_zip(tmp_path: Path):
    z = tmp_path / "PhoneCtl-0.1.0-win-x64.zip"
    z.write_bytes(b"PK\x05\x06" + b"\x00" * 18)
    r = _run("--dry-run", "--no-gate", "--no-dmg", "--no-docs", "--version", "0.1.0",
             "--out", str(tmp_path / "out"), "--win-zip", str(z))
    assert r.returncode == 0, r.stderr
    assert "Windows 绿色 zip" in r.stdout
    assert "PhoneCtl-0.1.0-win-x64.zip" in r.stdout and "win32-amd64" in r.stdout
    assert not (tmp_path / "out").exists(), "dry-run 不应该写文件"
    r2 = _run("--dry-run", "--no-gate", "--no-dmg", "--no-docs", "--win-zip", str(tmp_path / "nope.zip"))
    assert r2.returncode == 2 and "不存在" in r2.stderr


def test_release_manifest_includes_windows_zip(tmp_path: Path):
    out = tmp_path / "v0.1.0"
    out.mkdir()
    (out / "PhoneCtl-0.1.0.dmg").write_bytes(b"dmg")
    (out / "PhoneCtl-0.1.0-win-x64.zip").write_bytes(b"zip")
    m = relman.build_manifest(out, "0.1.0")
    assert "win32-amd64" in m["downloads"]
    assert m["downloads"]["win32-amd64"]["size"] == 3
    assert "PhoneCtl-0.1.0-win-x64.zip" in (out / "SHA256SUMS").read_text(encoding="utf-8")
