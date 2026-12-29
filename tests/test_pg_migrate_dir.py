"""tests/test_pg_migrate_dir.py — 批量目录迁移（dry-run 单测 + CLI/错误汇总）。"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from phonectl.cli import main as cli_main
from phonectl.pg_migrate import PostgresMigrateError, migrate_sqlite_dir


def _mk(path: Path, table: str = "items") -> None:
    c = sqlite3.connect(path)
    c.execute(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT)")
    c.execute(f"INSERT INTO {table} (name) VALUES (?)", ("甲",))
    c.commit()
    c.close()


def test_migrate_dir_dry_run_and_errors(tmp_path: Path):
    d = tmp_path / "dbs"
    d.mkdir()
    _mk(d / "a.db", "alpha")
    _mk(d / "b.db", "beta")
    (d / "notes.txt").write_text("ignore", encoding="utf-8")
    rep = migrate_sqlite_dir(d, "", schema="s1", dry_run=True)
    assert rep["ok"] is True and rep["files_total"] == 2 and rep["migrated"] == 2 and rep["failed"] == 0
    assert [Path(r["file"]).name for r in rep["results"]] == ["a.db", "b.db"]
    assert rep["results"][0]["result"]["tables"][0]["name"] == "alpha"
    # 非法/损坏文件收集为单文件错误，不中断其他（continue_on_error）
    (d / "c.db").write_bytes(b"not a sqlite database")
    rep2 = migrate_sqlite_dir(d, "", schema="s1", dry_run=True)
    assert rep2["ok"] is False and rep2["files_total"] == 3
    assert rep2["failed"] == 1 and rep2["migrated"] == 2
    bad = [r for r in rep2["results"] if not r["ok"]][0]
    assert Path(bad["file"]).name == "c.db" and "error" in bad
    # 不存在目录 / 无匹配文件
    with pytest.raises(PostgresMigrateError) as e:
        migrate_sqlite_dir(tmp_path / "nope", "", dry_run=True)
    assert e.value.code == "dir_not_found"
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(PostgresMigrateError) as e2:
        migrate_sqlite_dir(empty, "", dry_run=True)
    assert e2.value.code == "no_files"


def test_cli_migrate_dir_dry_run_json(tmp_path: Path, capsys):
    d = tmp_path / "dbs"
    d.mkdir()
    _mk(d / "a.db", "alpha")
    rc = cli_main(["db", "migrate-dir", "--sqlite-dir", str(d), "--postgres", "",
                   "--schema", "s2", "--dry-run", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and out["ok"] is True and out["migrated"] == 1
    assert out["results"][0]["result"]["tables"][0]["name"] == "alpha"
    # 子命令参数完整性：migrate-dir 需要 --sqlite-dir（缺 → rc 非 0/SystemExit）
    with pytest.raises(SystemExit):
        cli_main(["db", "migrate-dir", "--postgres", ""])
