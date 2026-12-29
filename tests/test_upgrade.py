"""tests/test_upgrade.py — 升级检查（离线 release manifest）与数据目录迁移。"""
from __future__ import annotations

import json
import sqlite3
import zipfile
from pathlib import Path

import pytest

from phonectl.cli import main as cli_main
from phonectl.upgrade import (
    UpgradeError,
    check_update,
    compare_versions,
    load_manifest,
    migrate_data_dir,
    migrate_db,
    migrate_targets,
    parse_version,
    platform_key,
)


def _write_old_dbs(data_dir: Path) -> None:
    """造一批旧版结构库：schedules 缺 kind/payload、market listings 缺 canary_*、licensing 缺 licenses/license_events。"""
    data_dir.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(data_dir / "schedules.db")
    c.execute("CREATE TABLE schedules (name TEXT PRIMARY KEY, flow TEXT NOT NULL, vars TEXT NOT NULL DEFAULT '{}',"
              " enabled INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL)")
    c.execute("INSERT INTO schedules (name, flow, created_at) VALUES ('s1','demo','2026-01-01')")
    c.commit(); c.close()
    c = sqlite3.connect(data_dir / "market.db")
    c.execute("CREATE TABLE listings (id TEXT PRIMARY KEY, name TEXT NOT NULL, version TEXT NOT NULL,"
              " content TEXT NOT NULL, sha256 TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',"
              " created_at REAL NOT NULL, updated_at REAL NOT NULL)")
    c.execute("INSERT INTO listings (id, name, version, content, sha256, created_at, updated_at)"
              " VALUES ('l1','旧脚本','1.0.0','x','h',1,1)")
    c.commit(); c.close()
    c = sqlite3.connect(data_dir / "licensing.db")
    c.execute("CREATE TABLE activations (license_jti TEXT NOT NULL, device_code TEXT NOT NULL, fingerprint TEXT NOT NULL,"
              " activated_at REAL NOT NULL, last_seen_at REAL NOT NULL, active INTEGER NOT NULL DEFAULT 1,"
              " PRIMARY KEY (license_jti, device_code, fingerprint))")
    c.commit(); c.close()
    # 无关库（不应被改动，也不应建 _schema_migrations）
    c = sqlite3.connect(data_dir / "tenants.db")
    c.execute("CREATE TABLE t (id TEXT PRIMARY KEY, name TEXT)")
    c.execute("INSERT INTO t VALUES ('t1','团队A')")
    c.commit(); c.close()


def _cols(db: Path, table: str) -> set[str]:
    c = sqlite3.connect(db)
    try:
        return {r[1] for r in c.execute(f"PRAGMA table_info({table})").fetchall()}
    finally:
        c.close()


def _tables(db: Path) -> set[str]:
    c = sqlite3.connect(db)
    try:
        return {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    finally:
        c.close()


# ---------------------------------------------------------------- 版本比较
def test_version_parse_and_compare():
    assert parse_version("0.1.0") == (0, 1, 0)
    assert parse_version("v1.2.3-rc1") == (1, 2, 3)
    assert compare_versions("0.1.0", "0.2.0") == -1
    assert compare_versions("0.10.0", "0.9.9") == 1
    assert compare_versions("1.0.0", "1.0.0") == 0
    with pytest.raises(UpgradeError) as e:
        parse_version("1.2")
    assert e.value.code == "bad_version"


# ---------------------------------------------------------------- manifest / check
def test_load_manifest_local_file_env_file_uri_and_http(tmp_path: Path, monkeypatch):
    m = {"latest": "0.2.0", "min_version": "0.1.0", "notes": "修复若干问题",
         "downloads": {"darwin-arm64": {"url": "https://example.com/PhoneCtl-0.2.0.dmg", "sha256": "ab" * 32, "size": 64}}}
    f = tmp_path / "manifest.json"
    f.write_text(json.dumps(m), encoding="utf-8")
    got = load_manifest(str(f))
    assert got["latest"] == "0.2.0" and got["_source"] == str(f)
    # 环境变量
    monkeypatch.setenv("PHONECTL_UPDATE_MANIFEST", str(f))
    assert load_manifest()["latest"] == "0.2.0"
    # file://
    assert load_manifest(f.as_uri())["latest"] == "0.2.0"
    # http(s)：mock _http_get
    import phonectl.upgrade as up
    monkeypatch.setattr(up, "_http_get", lambda url, timeout=5.0: json.dumps(m))
    assert load_manifest("https://releases.example.com/manifest.json")["latest"] == "0.2.0"
    # 缺失/非法
    monkeypatch.delenv("PHONECTL_UPDATE_MANIFEST", raising=False)
    with pytest.raises(UpgradeError) as e:
        load_manifest(None)
    assert e.value.code == "no_manifest"
    with pytest.raises(UpgradeError) as e:
        load_manifest(str(tmp_path / "nope.json"))
    assert e.value.code == "manifest_not_found"
    (tmp_path / "bad.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(UpgradeError) as e:
        load_manifest(str(tmp_path / "bad.json"))
    assert e.value.code == "bad_manifest"
    (tmp_path / "bad2.json").write_text(json.dumps({"notes": "无 latest"}), encoding="utf-8")
    with pytest.raises(UpgradeError) as e:
        load_manifest(str(tmp_path / "bad2.json"))
    assert e.value.code == "bad_manifest"
    (tmp_path / "bad3.json").write_text(json.dumps({"latest": "0.2.0", "downloads": {"darwin-arm64": {"sha256": "x"}}}), encoding="utf-8")
    with pytest.raises(UpgradeError) as e:
        load_manifest(str(tmp_path / "bad3.json"))
    assert e.value.code == "bad_manifest"


def test_check_update_variants():
    m = {"latest": "0.2.0", "min_version": "0.1.0", "notes": "n", "released_at": "2026-12-24",
         "downloads": {"darwin-arm64": {"url": "https://example.com/a.dmg", "sha256": "cd" * 32, "size": 123}},
         "_source": "mem"}
    r = check_update(m, current="0.1.0", plat="darwin-arm64")
    assert r["update_available"] and not r["up_to_date"] and r["compatible"]
    assert r["artifact"]["url"] == "https://example.com/a.dmg" and r["artifact"]["sha256"] == "cd" * 32
    assert r["auto_apply"] is False and r["notes"] == "n"
    # 已是最新
    r2 = check_update(m, current="0.2.0", plat="darwin-arm64")
    assert r2["up_to_date"] and not r2["update_available"]
    # 当前版本低于 min_version：不兼容
    r3 = check_update(m, current="0.0.9", plat="darwin-arm64")
    assert r3["update_available"] and not r3["compatible"]
    # 当前平台没有产物
    r4 = check_update(m, current="0.1.0", plat="linux-x86_64")
    assert r4["artifact"] is None
    assert platform_key().startswith(("darwin-", "linux-", "win32-"))


# ---------------------------------------------------------------- 迁移
def test_migrate_data_dir_applies_migrations_with_pre_backup_and_is_idempotent(tmp_path: Path):
    d = tmp_path / "data"
    _write_old_dbs(d)
    # dry-run：不改库、不备份，报告待迁移
    before = {
        "schedules": _cols(d / "schedules.db", "schedules"),
        "market": _cols(d / "market.db", "listings"),
        "licensing": _tables(d / "licensing.db"),
    }
    dr = migrate_data_dir(d, dry_run=True)
    assert dr["ok"] and dr["pending_total"] == 3 and dr["applied_total"] == 0
    assert dr["backup"] is None
    assert _cols(d / "schedules.db", "schedules") == before["schedules"]
    assert _cols(d / "market.db", "listings") == before["market"]
    assert _tables(d / "licensing.db") == before["licensing"]

    # 真正迁移：先备份，再迁移
    res = migrate_data_dir(d)
    assert res["ok"] and res["applied_total"] == 3, res
    assert res["backup"] and Path(res["backup"]["archive"]).exists()
    assert int(res["backup"]["files"]) >= 4
    # 备份必须是迁移前快照（旧结构）
    with zipfile.ZipFile(res["backup"]["archive"]) as zf:
        manifest = json.loads(zf.read("manifest.json"))
        assert "market.db" in manifest["files"] and "schedules.db" in manifest["files"]
        snap = tmp_path / "snap-market.db"
        snap.write_bytes(zf.read("market.db"))
    assert "canary_version" not in _cols(snap, "listings")

    # 迁移后结构
    assert {"kind", "payload"} <= _cols(d / "schedules.db", "schedules")
    assert "canary_version" in _cols(d / "market.db", "listings") and "canary_reject_reason" in _cols(d / "market.db", "listings")
    assert {"licenses", "license_events", "activations"} <= _tables(d / "licensing.db")
    # 原数据保留
    c = sqlite3.connect(d / "market.db")
    assert c.execute("SELECT name FROM listings WHERE id='l1'").fetchone()[0] == "旧脚本"
    c.close()
    # 无关库未被动过（不建 _schema_migrations）
    assert "_schema_migrations" not in _tables(d / "tenants.db")
    # 迁移记录已写入 _schema_migrations
    c = sqlite3.connect(d / "market.db")
    rec = {r[0] for r in c.execute("SELECT id FROM _schema_migrations").fetchall()}
    c.close()
    assert "0002_market_canary_columns" in rec

    # 幂等重跑：不再应用迁移（并再生成一次备份）
    res2 = migrate_data_dir(d)
    assert res2["ok"] and res2["applied_total"] == 0 and res2["pending_total"] == 0
    mk = [x for x in res2["databases"] if x["name"] == "market.db"][0]
    assert "0002_market_canary_columns" in mk["already_applied"]


def test_migrate_reports_corrupt_db_and_continues(tmp_path: Path):
    d = tmp_path / "data"
    _write_old_dbs(d)
    (d / "broken.db").write_bytes(b"this is not a sqlite database" * 10)
    res = migrate_data_dir(d, backup=False)
    assert res["ok"] is False
    by = {x["name"]: x for x in res["databases"]}
    assert by["broken.db"]["integrity"] != "ok" and by["broken.db"]["error"]
    # 其它库仍然被迁移
    assert {"kind", "payload"} <= _cols(d / "schedules.db", "schedules")
    assert res["applied_total"] == 3
    # 单库直接调用
    one = migrate_db(d / "broken.db", dry_run=True)
    assert one["integrity"] != "ok"
    # 备份模式遇到坏库会明确失败（不静默）
    res3 = migrate_targets([d], backup=True)
    assert res3["ok"] is False  # backup_failed → target 级 error
    assert res3["targets"][0].get("error", "").startswith("backup_failed")


def test_migrate_targets_skips_missing_and_dedupes(tmp_path: Path):
    d = tmp_path / "data"
    _write_old_dbs(d)
    res = migrate_targets([d, d, tmp_path / "missing"], backup=False)
    assert res["ok"] and res["applied_total"] == 3
    assert len(res["targets"]) == 2
    assert res["targets"][1].get("skipped") == "not_found"


# ---------------------------------------------------------------- CLI
def test_cli_upgrade_check_and_migrate(tmp_path: Path, capsys, monkeypatch):
    monkeypatch.delenv("PHONECTL_UPDATE_MANIFEST", raising=False)
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"latest": "9.9.9", "notes": "大版本", "min_version": "0.1.0",
                                    "downloads": {platform_key(): {"url": "https://example.com/x.dmg", "sha256": "ff" * 32}}}),
                        encoding="utf-8")
    rc = cli_main(["upgrade", "--check", "--manifest", str(manifest), "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["latest"] == "9.9.9" and out["update_available"] and out["artifact"]["url"].endswith("x.dmg")

    rc = cli_main(["upgrade", "--check", "--manifest", str(manifest)])
    assert rc == 0
    txt = capsys.readouterr().out
    assert "当前版本" in txt and "9.9.9" in txt and "有可用更新" in txt

    # 没有更新源 → 非 0 + stderr 说明
    rc = cli_main(["upgrade", "--check"])
    assert rc == 1 and "no_manifest" in capsys.readouterr().err

    # migrate CLI
    d = tmp_path / "data"
    _write_old_dbs(d)
    rc = cli_main(["upgrade", "--migrate", "--data-dir", str(d), "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] and out["applied_total"] == 3 and out["targets"][0]["backup"]
    rc = cli_main(["upgrade", "--migrate", "--data-dir", str(d), "--dry-run", "--json"])
    assert rc == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2["ok"] and out2["applied_total"] == 0 and out2["pending_total"] == 0
    rc = cli_main(["upgrade", "--migrate", "--data-dir", str(d)])
    assert rc == 0
    assert "合计" in capsys.readouterr().out
