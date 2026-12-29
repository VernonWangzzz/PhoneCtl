from __future__ import annotations

import os
from pathlib import Path

from phonectl.config import Config


def test_config_asset_dirs_fallback_when_cwd_readonly(tmp_path: Path, monkeypatch):
    """Finder 启动的 .app cwd=/ 只读：templates/profiles 必须回落到数据目录（否则 serve 启动即崩）。"""
    ro = tmp_path / "ro"
    ro.mkdir()
    ro.chmod(0o500)
    try:
        monkeypatch.chdir(ro)
        monkeypatch.delenv("PHONECTL_TEMPLATES_DIR", raising=False)
        monkeypatch.delenv("PHONECTL_PROFILES_DIR", raising=False)
        cfg = Config(data_root=tmp_path / "data")
        assert cfg.templates_dir == tmp_path / "data" / "templates"
        assert cfg.profiles_dir == tmp_path / "data" / "profiles"
        cfg.ensure_dirs()
        assert (tmp_path / "data" / "templates").is_dir()
        assert (tmp_path / "data" / "profiles").is_dir()
    finally:
        ro.chmod(0o700)


def test_config_asset_dirs_keep_cwd_when_writable(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PHONECTL_TEMPLATES_DIR", raising=False)
    monkeypatch.delenv("PHONECTL_PROFILES_DIR", raising=False)
    cfg = Config(data_root=tmp_path / "data")
    assert cfg.templates_dir == tmp_path / "templates"
    assert cfg.profiles_dir == tmp_path / "profiles"


def test_config_asset_dirs_env_override(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PHONECTL_TEMPLATES_DIR", str(tmp_path / "t"))
    monkeypatch.setenv("PHONECTL_PROFILES_DIR", str(tmp_path / "p"))
    cfg = Config(data_root=tmp_path / "data")
    assert cfg.templates_dir == tmp_path / "t" and cfg.profiles_dir == tmp_path / "p"


def test_config_data_root_env_still_wins(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("PHONECTL_DATA", str(tmp_path / "custom"))
    assert Config().data_root == tmp_path / "custom"
    assert os.fspath(Config().data_root) == str(tmp_path / "custom")


def test_frozen_seeds_profiles_and_templates_from_bundle(tmp_path: Path, monkeypatch):
    """冻结态首次运行：把包内 _MEIPASS/profiles、templates 铺到数据目录（不覆盖用户已有文件）。"""
    import sys

    me = tmp_path / "me"
    (me / "profiles").mkdir(parents=True)
    (me / "profiles" / "flows.json").write_text('{"flows": []}', encoding="utf-8")
    (me / "profiles" / "keep-me.json").write_text("bundled-default", encoding="utf-8")
    (me / "templates").mkdir()
    (me / "templates" / "a.png").write_bytes(b"png")
    monkeypatch.setattr(sys, "_MEIPASS", str(me), raising=False)
    ro = tmp_path / "ro"
    ro.mkdir()
    ro.chmod(0o500)
    try:
        monkeypatch.chdir(ro)
        monkeypatch.delenv("PHONECTL_PROFILES_DIR", raising=False)
        monkeypatch.delenv("PHONECTL_TEMPLATES_DIR", raising=False)
        data = tmp_path / "data"
        (data / "profiles").mkdir(parents=True)
        (data / "profiles" / "keep-me.json").write_text("user-edited", encoding="utf-8")
        cfg = Config(data_root=data)
        assert cfg.profiles_dir == data / "profiles"
        assert (data / "profiles" / "flows.json").read_text(encoding="utf-8") == '{"flows": []}'
        assert (data / "profiles" / "keep-me.json").read_text(encoding="utf-8") == "user-edited"
        assert (data / "templates" / "a.png").is_file()
    finally:
        ro.chmod(0o700)


def test_source_mode_does_not_seed_from_bundle(tmp_path: Path, monkeypatch):
    import sys

    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    monkeypatch.chdir(tmp_path)
    cfg = Config(data_root=tmp_path / "data")
    assert cfg.profiles_dir == tmp_path / "profiles"
    assert not (tmp_path / "data" / "profiles" / "flows.json").exists()


def test_frozen_ignores_writable_cwd(tmp_path: Path, monkeypatch):
    """冻结态即使用户在可写目录里启动，profiles/templates 也必须落数据目录（别写到 cwd 的随机目录）。"""
    import sys

    me = tmp_path / "me"
    (me / "profiles").mkdir(parents=True)
    (me / "profiles" / "flows.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(sys, "_MEIPASS", str(me), raising=False)
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    monkeypatch.delenv("PHONECTL_PROFILES_DIR", raising=False)
    monkeypatch.delenv("PHONECTL_TEMPLATES_DIR", raising=False)
    data = tmp_path / "data"
    cfg = Config(data_root=data)
    assert cfg.profiles_dir == data / "profiles" and cfg.templates_dir == data / "templates"
    assert (data / "profiles" / "flows.json").is_file()
    assert not (work / "profiles").exists()
