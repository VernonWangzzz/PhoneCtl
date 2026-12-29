from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SMOKE = ROOT / "tools" / "client-smoke.py"


def _run(*args: str, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(SMOKE), *args], capture_output=True, text=True, timeout=timeout)


def test_client_smoke_help_and_arg_errors(tmp_path: Path):
    r = _run("--help")
    assert r.returncode == 0 and "--dmg" in r.stdout
    r = _run()
    assert r.returncode == 2 and "需要 --dmg" in r.stderr
    r = _run("--dmg", str(tmp_path / "missing.dmg"))
    assert r.returncode == 2 and "dmg 不存在" in r.stderr
    r = _run("--app", str(tmp_path / "Nope.app"))
    assert r.returncode == 2 and "app 不存在" in r.stderr


@pytest.mark.skipif(sys.platform != "darwin", reason="hdiutil 仅 macOS")
def test_client_smoke_bad_dmg_attaches_fails_cleanly(tmp_path: Path):
    """不是合法 dmg：hdiutil attach 失败要报错退出 1，且不留下挂载/临时进程。"""
    fake = tmp_path / "fake.dmg"
    fake.write_bytes(b"not a dmg")
    r = _run("--dmg", str(fake), "--json", timeout=120)
    assert r.returncode == 1
    assert '"ok": false' in r.stdout.replace('":false', '": false') or '"ok":false' in r.stdout
    assert "hdiutil attach" in r.stdout


def test_client_smoke_zip_missing_files_reports_errors(tmp_path: Path):
    """Windows zip：缺 README/静态资源时直接报错（不启动 exe），便于 macOS 上也能单测。"""
    import zipfile

    z = tmp_path / "PhoneCtl-0.1.0-win-x64.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("PhoneCtl.exe", b"MZ")
        zf.writestr("resources/bin/phonectl.exe", b"MZ")
    r = _run("--zip", str(z), "--json", timeout=60)
    assert r.returncode == 1
    assert '"ok": false' in r.stdout.replace('":false', '": false') or '"ok":false' in r.stdout
    assert "README.txt" in r.stdout
    assert "web_index" in r.stdout


def test_client_smoke_zip_slip_rejected(tmp_path: Path):
    import zipfile

    z = tmp_path / "evil.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("../evil.txt", b"x")
    r = _run("--zip", str(z), "--json", timeout=60)
    assert r.returncode == 1
    assert "非法 zip 成员" in r.stdout


def test_client_smoke_zip_missing_and_help():
    r = _run("--help")
    assert r.returncode == 0 and "--zip" in r.stdout
    r = _run("--zip", "/nonexistent/PhoneCtl-0.1.0-win-x64.zip")
    assert r.returncode == 2 and "zip 不存在" in r.stderr
