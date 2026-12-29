from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from phonectl.devices import scrcpy_stream as ss

ROOT = Path(__file__).resolve().parents[1]


def test_repo_bundled_scrcpy_server_matches_sha():
    """third_party/scrcpy/scrcpy-server-v5.1 必须入库且 sha256 与常量一致（离线投屏依赖它）。"""
    p = ROOT / "third_party" / "scrcpy" / ss.SCRCPY_SERVER_NAME
    assert p.is_file(), f"缺少 {p}"
    assert ss._sha256(p) == ss.SCRCPY_SERVER_SHA256
    assert p.stat().st_size == 734514


def test_ensure_server_prefers_bundled_asset(tmp_path: Path, monkeypatch):
    """内置目录命中就返回它（不下载、不写 data_root）。"""
    bundled = tmp_path / "assets"
    bundled.mkdir()
    cand = bundled / ss.SCRCPY_SERVER_NAME
    cand.write_bytes(b"x")
    monkeypatch.setattr(ss, "_bundled_dirs", lambda: [bundled])
    monkeypatch.setattr(ss, "_sha256", lambda p: ss.SCRCPY_SERVER_SHA256)
    monkeypatch.delenv("PHONECTL_SCRCPY_SERVER", raising=False)
    monkeypatch.setenv("PHONECTL_SCRCPY_AUTODOWNLOAD", "0")
    assert ss.ensure_server_file(tmp_path / "data") == cand


def test_ensure_server_ignores_bundled_with_bad_sha(tmp_path: Path, monkeypatch, capsys):
    bundled = tmp_path / "assets"
    bundled.mkdir()
    (bundled / ss.SCRCPY_SERVER_NAME).write_bytes(b"corrupted")
    monkeypatch.setattr(ss, "_bundled_dirs", lambda: [bundled])
    monkeypatch.delenv("PHONECTL_SCRCPY_SERVER", raising=False)
    monkeypatch.setenv("PHONECTL_SCRCPY_AUTODOWNLOAD", "0")
    with pytest.raises(RuntimeError) as e:
        ss.ensure_server_file(tmp_path / "data")
    assert "校验不符" in capsys.readouterr().err
    assert "PHONECTL_SCRCPY_SERVER" in str(e.value)


def test_ensure_server_env_override_wins(tmp_path: Path, monkeypatch):
    p = tmp_path / "custom-server"
    p.write_bytes(b"x")
    monkeypatch.setenv("PHONECTL_SCRCPY_SERVER", str(p))
    assert ss.ensure_server_file(tmp_path / "data") == p

    monkeypatch.setenv("PHONECTL_SCRCPY_SERVER", str(tmp_path / "missing"))
    with pytest.raises(RuntimeError):
        ss.ensure_server_file(tmp_path / "data")


def test_ensure_server_uses_data_root_copy_when_valid(tmp_path: Path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    shutil.copyfile(ROOT / "third_party" / "scrcpy" / ss.SCRCPY_SERVER_NAME, data / ss.SCRCPY_SERVER_NAME)
    monkeypatch.delenv("PHONECTL_SCRCPY_SERVER", raising=False)
    assert ss.ensure_server_file(data) == data / ss.SCRCPY_SERVER_NAME
