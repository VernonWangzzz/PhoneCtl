from __future__ import annotations

import json
import sqlite3
import stat
import zipfile
from pathlib import Path

import pytest

from phonectl.backup import (
    BackupError,
    collect_diag,
    create_backup,
    inspect_backup,
    redact,
    restore_backup,
)
from phonectl.cli import main as cli_main


def _make_data(tmp_path: Path) -> Path:
    d = tmp_path / "data"
    d.mkdir()
    conn = sqlite3.connect(d / "tenants.db")
    conn.execute("CREATE TABLE t (id TEXT PRIMARY KEY, name TEXT)")
    conn.execute("INSERT INTO t VALUES ('t1','团队A')")
    conn.commit()
    conn.close()
    conn = sqlite3.connect(d / "audit.db")
    conn.execute("CREATE TABLE a (id INTEGER PRIMARY KEY, msg TEXT)")
    conn.execute("INSERT INTO a (msg) VALUES ('hello')")
    conn.commit()
    conn.close()
    (d / "groups.json").write_text(json.dumps({"groups": {"team": ["dev1"]}}), encoding="utf-8")
    (d / "flows.json").write_text(json.dumps({"demo": {"steps": ["observe"]}}), encoding="utf-8")
    (d / "tenants" / "t1").mkdir(parents=True)
    (d / "tenants" / "t1" / "flows.json").write_text('{"f":{"steps":["observe"]}}', encoding="utf-8")
    (d / "ui_templates").mkdir()
    (d / "ui_templates" / "tpl.json").write_text('{"id":"tpl1"}', encoding="utf-8")
    (d / "token").write_text("supersecret-token-value")
    (d / "runs" / "r1").mkdir(parents=True)
    (d / "runs" / "r1" / "report.md").write_text("report")
    (d / "app.log").write_text(
        "line1 token=supersecret-token-value api_key=AKIA123 pck_ABCdef123 Bearer abc.def PCL1.xxxx.yyyy\n"
        "url /api?token=tok123&x=1\nnormal line\n", encoding="utf-8")
    return d


def test_redact():
    s = redact("token=abc secret: xyz password=pw pck_ABC123 PCL1.aa.bb Bearer zz /x?api_key=KEY1&y=2")
    for leak in ("abc", "xyz", "pw", "pck_ABC123", "PCL1.aa.bb", "Bearer zz", "KEY1"):
        assert leak not in s, leak
    assert "normal line" in redact("normal line")
    assert "***" in s


def test_backup_restore_roundtrip_and_manifest(tmp_path: Path):
    d = _make_data(tmp_path)
    arch = tmp_path / "backup.zip"
    res = create_backup(d, arch)
    assert res["ok"] and res["files"] >= 6 and arch.exists()
    assert stat.S_IMODE(arch.stat().st_mode) == 0o600
    with zipfile.ZipFile(arch) as zf:
        names = set(zf.namelist())
        m = json.loads(zf.read("manifest.json"))
    assert "tenants.db" in names and "groups.json" in names and "tenants/t1/flows.json" in names
    assert "audit.db" in names and "ui_templates/tpl.json" in names
    assert "token" not in names and not any(n.startswith("runs/") for n in names)
    assert m["schema"] == 1 and m["include_token"] is False and len(m["files"]) == res["files"]
    info = inspect_backup(arch)
    assert info["files"] == res["files"] and info["missing"] == []
    # 恢复
    target = tmp_path / "restored"
    rr = restore_backup(arch, target)
    assert rr["ok"] and rr["restored"] == res["files"]
    c = sqlite3.connect(target / "tenants.db")
    assert c.execute("SELECT name FROM t WHERE id='t1'").fetchone()[0] == "团队A"
    c.close()
    assert json.loads((target / "groups.json").read_text())["groups"]["team"] == ["dev1"]
    assert not (target / "token").exists() and not (target / "runs").exists()
    # 冲突：无 force 拒绝；force 覆盖
    with pytest.raises(BackupError) as e:
        restore_backup(arch, target)
    assert e.value.code == "target_not_empty"
    (target / "groups.json").write_text("{}")
    rr2 = restore_backup(arch, target, force=True)
    assert rr2["ok"] and json.loads((target / "groups.json").read_text())["groups"]["team"] == ["dev1"]


def test_backup_include_token_and_runs(tmp_path: Path):
    d = _make_data(tmp_path)
    arch = tmp_path / "full.zip"
    res = create_backup(d, arch, include_token=True, include_runs=True)
    with zipfile.ZipFile(arch) as zf:
        names = set(zf.namelist())
    assert "token" in names and "runs/r1/report.md" in names
    target = tmp_path / "full-restored"
    restore_backup(arch, target)
    assert (target / "token").read_text() == "supersecret-token-value"
    assert stat.S_IMODE((target / "token").stat().st_mode) == 0o600
    assert res["include_token"] and res["include_runs"]


def test_restore_rejects_tamper_and_unsafe_paths(tmp_path: Path):
    d = _make_data(tmp_path)
    arch = tmp_path / "ok.zip"
    create_backup(d, arch)
    # 篡改内容但不更新 manifest
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(arch) as zin, zipfile.ZipFile(bad, "w") as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "groups.json":
                data = b'{"tampered": true}'
            zout.writestr(item, data)
    with pytest.raises(BackupError) as e:
        restore_backup(bad, tmp_path / "x")
    assert e.value.code == "checksum_mismatch"
    # 路径穿越
    evil = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"schema": 1, "files": {"../evil.txt": {"sha256": "x", "size": 1}}}))
        zf.writestr("../evil.txt", "x")
    with pytest.raises(BackupError) as e2:
        restore_backup(evil, tmp_path / "y")
    assert e2.value.code == "unsafe_path"
    # 缺少 manifest
    noman = tmp_path / "noman.zip"
    with zipfile.ZipFile(noman, "w") as zf:
        zf.writestr("a.txt", "a")
    with pytest.raises(BackupError) as e3:
        restore_backup(noman, tmp_path / "z")
    assert e3.value.code == "missing_manifest"


def test_diag_zip_integrity_and_redaction(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("PHONECTL_TEST_SECRET", "very-secret-value")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-should-not-appear")
    d = _make_data(tmp_path)
    out = tmp_path / "diag.zip"
    res = collect_diag(d, out, logs=[str(d / "app.log")], probe=True)
    assert res["ok"] and res["databases"] == 2 and res["db_bad"] == []
    assert "PHONECTL_TEST_SECRET" in res["env_present"] and "DEEPSEEK_API_KEY" in res["env_present"]
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    with zipfile.ZipFile(out) as zf:
        names = zf.namelist()
        diag = json.loads(zf.read("diag.json"))
        logs = "\n".join(zf.read(n).decode("utf-8") for n in names if n.startswith("logs/"))
    assert diag["app_version"] == "0.1.0" and diag["data_dir_writable"] is True
    assert {x["integrity"] for x in diag["databases"]} == {"ok"}
    assert "control" in diag["probes"] and "wda" in diag["probes"]
    # 秘密值绝不入包
    blob = json.dumps(diag) + logs
    for leak in ("supersecret-token-value", "AKIA123", "pck_ABCdef123", "tok123", "very-secret-value", "sk-should-not-appear"):
        assert leak not in blob, leak
    assert "normal line" in logs
    assert "logs/" in "".join(names)


def test_backup_diag_restore_cli(tmp_path: Path, capsys):
    d = _make_data(tmp_path)
    arch = tmp_path / "cli.zip"
    assert cli_main(["backup", "--data-dir", str(d), "--out", str(arch)]) == 0
    assert "备份完成:" in capsys.readouterr().out
    target = tmp_path / "cli-restored"
    assert cli_main(["restore", str(arch), "--data-dir", str(target)]) == 0
    assert "恢复完成:" in capsys.readouterr().out and (target / "groups.json").exists()
    # 二次恢复无 force 返回 1
    assert cli_main(["restore", str(arch), "--data-dir", str(target)]) == 1
    assert "target_not_empty" in capsys.readouterr().err
    diag_out = tmp_path / "cli-diag.zip"
    assert cli_main(["diag", "--data-dir", str(d), "--out", str(diag_out), "--log", str(d / "app.log")]) == 0
    assert "诊断包:" in capsys.readouterr().out and diag_out.exists()
