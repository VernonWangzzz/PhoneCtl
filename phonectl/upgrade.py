"""升级检查（离线 release manifest）与数据目录迁移（幂等、迁移前自动备份）。

设计取舍（如实）：
- 「自动更新」目前只做**检查**（比对版本/说明/适用产物），不自动下载与替换正在运行的 `.app`；
  安装新包仍由用户手工完成（下载/替换 + 重新打开）。
- 数据目录迁移只覆盖本模块登记过的 SQLite 库（`schedules.db` / `market.db` / `licensing.db`），
  其余库（tenants/billing/audit 等）由各自服务启动时自动建表；迁移前默认先调用 `phonectl.backup.create_backup`
  生成一致性快照，迁移是幂等的（记录在库内 `_schema_migrations` 表）。
"""
from __future__ import annotations

import json
import os
import platform as _platform
import re
import sqlite3
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable

from phonectl import __version__

MAX_MANIFEST_BYTES = 256 * 1024
DB_SUFFIXES = (".db", ".sqlite", ".sqlite3")

_VER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:[-+].*)?$")


class UpgradeError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


# ---------------------------------------------------------------- 版本比较
def parse_version(version: str) -> tuple[int, int, int]:
    m = _VER_RE.match(str(version or "").strip())
    if not m:
        raise UpgradeError("bad_version", f"版本号格式非法（需 X.Y.Z）: {version!r}")
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def compare_versions(a: str, b: str) -> int:
    """a < b → -1；a == b → 0；a > b → 1（只比较 X.Y.Z，忽略 -rc/+build 后缀）。"""
    va, vb = parse_version(a), parse_version(b)
    return (va > vb) - (va < vb)


def platform_key() -> str:
    """产物平台键：`<sys.platform>-<machine.toLowerCase()>`，如 darwin-arm64 / linux-x86_64。"""
    return f"{sys.platform}-{(_platform.machine() or '').lower()}"


# ---------------------------------------------------------------- release manifest
def _http_get(url: str, timeout: float = 5.0) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": f"phonectl/{__version__}"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - manifest 来源由用户显式指定
        data = resp.read(MAX_MANIFEST_BYTES + 1)
    if len(data) > MAX_MANIFEST_BYTES:
        raise UpgradeError("manifest_too_large", f"manifest 超过 {MAX_MANIFEST_BYTES} 字节")
    return data.decode("utf-8", "replace")


def load_manifest(src: str | None = None) -> dict[str, Any]:
    """读取 release manifest（本地路径 / file:// / http(s)://，或环境变量 PHONECTL_UPDATE_MANIFEST）。"""
    src = (src or os.environ.get("PHONECTL_UPDATE_MANIFEST") or "").strip()
    if not src:
        raise UpgradeError("no_manifest", "未配置更新源（使用 --manifest 或环境变量 PHONECTL_UPDATE_MANIFEST）")
    if src.startswith(("http://", "https://")):
        raw = _http_get(src)
    elif src.startswith("file://"):
        p = Path(urllib.request.url2pathname(src[len("file://"):]))
        raw = _read_manifest_file(p)
    else:
        raw = _read_manifest_file(Path(src).expanduser())
    try:
        m = json.loads(raw)
    except Exception as exc:  # noqa: BLE001
        raise UpgradeError("bad_manifest", f"manifest 不是合法 JSON: {exc}") from exc
    if not isinstance(m, dict):
        raise UpgradeError("bad_manifest", "manifest 需为 JSON 对象")
    if not isinstance(m.get("latest"), str):
        raise UpgradeError("bad_manifest", "manifest 缺少 latest（字符串版本号）")
    parse_version(m["latest"])
    if m.get("min_version") is not None:
        parse_version(str(m["min_version"]))
    downloads = m.get("downloads")
    if downloads is not None:
        if not isinstance(downloads, dict):
            raise UpgradeError("bad_manifest", "manifest.downloads 需为对象（平台键 -> {url, sha256, size}）")
        for key, art in downloads.items():
            if not isinstance(art, dict) or not isinstance(art.get("url"), str) or not art["url"]:
                raise UpgradeError("bad_manifest", f"manifest.downloads[{key!r}] 缺少 url")
    out = dict(m)
    out["_source"] = src
    return out


def _read_manifest_file(p: Path) -> str:
    if not p.is_file():
        raise UpgradeError("manifest_not_found", f"manifest 不存在: {p}")
    try:
        return p.read_text(encoding="utf-8")
    except OSError as exc:
        raise UpgradeError("manifest_unreadable", f"读取 manifest 失败: {exc}") from exc


def check_update(manifest: dict[str, Any], *, current: str | None = None,
                 plat: str | None = None) -> dict[str, Any]:
    """比对当前版本与 manifest，返回结构化结果（不下载、不修改任何文件）。"""
    cur = current or __version__
    parse_version(cur)
    latest = str(manifest["latest"])
    min_v = str(manifest["min_version"]) if manifest.get("min_version") else ""
    avail = compare_versions(latest, cur) > 0
    compatible = True if not min_v else compare_versions(cur, min_v) >= 0
    pk = plat or platform_key()
    art = None
    downloads = manifest.get("downloads") or {}
    if isinstance(downloads, dict) and pk in downloads:
        a = downloads[pk]
        art = {"platform": pk, "url": a.get("url"), "sha256": a.get("sha256", ""), "size": a.get("size")}
    return {
        "ok": True,
        "current": cur,
        "latest": latest,
        "update_available": bool(avail),
        "up_to_date": not avail,
        "min_version": min_v,
        "compatible": bool(compatible),
        "notes": str(manifest.get("notes") or ""),
        "released_at": str(manifest.get("released_at") or ""),
        "platform": pk,
        "artifact": art,
        "source": str(manifest.get("_source") or ""),
        "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "auto_apply": False,  # 明确：本命令不会自动下载/替换安装包
    }


# ---------------------------------------------------------------- 数据目录迁移
def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def _table_cols(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}


_MARKET_CANARY_COLUMNS: list[tuple[str, str]] = [
    ("canary_version", "TEXT NOT NULL DEFAULT ''"),
    ("canary_content", "TEXT NOT NULL DEFAULT ''"),
    ("canary_sha256", "TEXT NOT NULL DEFAULT ''"),
    ("canary_filename", "TEXT NOT NULL DEFAULT ''"),
    ("canary_changelog", "TEXT NOT NULL DEFAULT ''"),
    ("canary_percent", "INTEGER NOT NULL DEFAULT 0"),
    ("canary_status", "TEXT NOT NULL DEFAULT ''"),
    ("canary_reject_reason", "TEXT NOT NULL DEFAULT ''"),
]

_LICENSING_SCHEMA = """
CREATE TABLE IF NOT EXISTS activations (
  license_jti TEXT NOT NULL,
  device_code TEXT NOT NULL,
  fingerprint TEXT NOT NULL,
  activated_at REAL NOT NULL,
  last_seen_at REAL NOT NULL,
  active INTEGER NOT NULL DEFAULT 1,
  PRIMARY KEY (license_jti, device_code, fingerprint)
);
CREATE INDEX IF NOT EXISTS idx_act_jti ON activations(license_jti);
CREATE TABLE IF NOT EXISTS licenses (
  jti TEXT PRIMARY KEY,
  device_code TEXT NOT NULL,
  plan TEXT NOT NULL,
  features TEXT NOT NULL DEFAULT '[]',
  max_concurrency INTEGER NOT NULL DEFAULT 1,
  max_devices INTEGER NOT NULL DEFAULT 1,
  issued_at TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  revoked INTEGER NOT NULL DEFAULT 0,
  revoked_at REAL,
  revoke_reason TEXT NOT NULL DEFAULT '',
  renewed_count INTEGER NOT NULL DEFAULT 0,
  last_renewed_at REAL,
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_licenses_device ON licenses(device_code);
CREATE TABLE IF NOT EXISTS license_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  jti TEXT NOT NULL,
  action TEXT NOT NULL,
  at REAL NOT NULL,
  detail TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_lic_events_jti ON license_events(jti);
"""


def _sched_detect(c: sqlite3.Connection) -> bool:
    if not _table_exists(c, "schedules"):
        return False
    cols = _table_cols(c, "schedules")
    return not {"kind", "payload"} <= cols


def _sched_apply(c: sqlite3.Connection) -> None:
    cols = _table_cols(c, "schedules")
    if "kind" not in cols:
        c.execute("ALTER TABLE schedules ADD COLUMN kind TEXT NOT NULL DEFAULT 'flow'")
    if "payload" not in cols:
        c.execute("ALTER TABLE schedules ADD COLUMN payload TEXT NOT NULL DEFAULT '{}'")


def _market_detect(c: sqlite3.Connection) -> bool:
    if not _table_exists(c, "listings"):
        return False
    cols = _table_cols(c, "listings")
    return any(name not in cols for name, _ in _MARKET_CANARY_COLUMNS)


def _market_apply(c: sqlite3.Connection) -> None:
    cols = _table_cols(c, "listings")
    for name, ddl in _MARKET_CANARY_COLUMNS:
        if name not in cols:
            c.execute(f"ALTER TABLE listings ADD COLUMN {name} {ddl}")


def _licensing_detect(c: sqlite3.Connection) -> bool:
    return not (_table_exists(c, "licenses") and _table_exists(c, "license_events"))


def _licensing_apply(c: sqlite3.Connection) -> None:
    c.executescript(_LICENSING_SCHEMA)


# 每条迁移：{id, db(文件名), detect(conn)->是否仍需迁移, apply(conn)}
MIGRATIONS: list[dict[str, Any]] = [
    {"id": "0001_schedules_kind_payload", "db": "schedules.db",
     "detect": _sched_detect, "apply": _sched_apply},
    {"id": "0002_market_canary_columns", "db": "market.db",
     "detect": _market_detect, "apply": _market_apply},
    {"id": "0003_licensing_registry_tables", "db": "licensing.db",
     "detect": _licensing_detect, "apply": _licensing_apply},
]

META_TABLE = "_schema_migrations"


def _meta_applied(c: sqlite3.Connection) -> set[str]:
    if not _table_exists(c, META_TABLE):
        return set()
    return {r[0] for r in c.execute(f"SELECT id FROM {META_TABLE}").fetchall()}


def _meta_record(c: sqlite3.Connection, mid: str, now: float) -> None:
    c.execute(f"CREATE TABLE IF NOT EXISTS {META_TABLE} (id TEXT PRIMARY KEY, applied_at REAL NOT NULL)")
    c.execute(f"INSERT OR REPLACE INTO {META_TABLE} (id, applied_at) VALUES (?, ?)", (mid, now))


def list_db_files(data_dir: str | Path) -> list[Path]:
    d = Path(data_dir)
    if not d.is_dir():
        return []
    return sorted(p for p in d.iterdir() if p.is_file() and p.suffix.lower() in DB_SUFFIXES)


def migrate_db(path: str | Path, *, dry_run: bool = False) -> dict[str, Any]:
    """对单个 SQLite 文件做完整性检查 + 适用迁移。"""
    p = Path(path)
    res: dict[str, Any] = {"name": p.name, "size_bytes": p.stat().st_size, "integrity": "unknown",
                           "applied": [], "already_applied": [], "pending": [], "error": ""}
    try:
        if dry_run:
            conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
        else:
            conn = sqlite3.connect(str(p))
    except sqlite3.Error as exc:
        res["integrity"] = "error"
        res["error"] = f"{type(exc).__name__}: {exc}"
        return res
    try:
        try:
            row = conn.execute("PRAGMA integrity_check").fetchone()
            integrity = str(row[0]) if row else "unknown"
        except sqlite3.Error as exc:
            res["integrity"] = "error"
            res["error"] = f"{type(exc).__name__}: {exc}"
            return res
        res["integrity"] = integrity
        if integrity.lower() != "ok":
            res["error"] = "integrity_check_failed"
            return res
        migrations = [m for m in MIGRATIONS if m["db"] == p.name]
        if not migrations:
            return res
        applied_ids = _meta_applied(conn)
        now = time.time()
        dirty = False
        for m in migrations:
            mid = m["id"]
            if mid in applied_ids:
                res["already_applied"].append(mid)
                continue
            detect: Callable[[sqlite3.Connection], bool] = m["detect"]
            if not detect(conn):
                # 结构已满足（例如新装/已由服务自动补列）：记录一下，免以后重复探测
                if not dry_run:
                    _meta_record(conn, mid, now)
                    dirty = True
                res["already_applied"].append(mid)
                continue
            if dry_run:
                res["pending"].append(mid)
                continue
            try:
                m["apply"](conn)
                _meta_record(conn, mid, now)
                dirty = True
                res["applied"].append(mid)
            except sqlite3.Error as exc:
                res["error"] = f"{mid}: {type(exc).__name__}: {exc}"
                if dirty:
                    conn.commit()
                return res
        if dirty:
            conn.commit()
    finally:
        conn.close()
    return res


def migrate_data_dir(data_dir: str | Path, *, dry_run: bool = False, backup: bool = True,
                     backup_out: str | Path | None = None) -> dict[str, Any]:
    """迁移一个数据目录：默认先做一致性备份，再逐库检查/迁移（幂等）。"""
    from phonectl.backup import BackupError, create_backup

    d = Path(data_dir)
    if not d.is_dir():
        raise UpgradeError("data_dir_not_found", f"数据目录不存在: {d}")
    dbs = list_db_files(d)
    backup_info: dict[str, Any] | None = None
    if not dry_run and backup and dbs:
        try:
            backup_info = create_backup(d, backup_out)
        except (BackupError, sqlite3.Error, OSError) as exc:
            code = getattr(exc, "code", type(exc).__name__)
            raise UpgradeError("backup_failed", f"迁移前备份失败（{code}）: {exc}") from exc
    results = [migrate_db(p, dry_run=dry_run) for p in dbs]
    ok = all(r["integrity"].lower() == "ok" and not r["error"] for r in results)
    return {
        "ok": ok,
        "data_dir": str(d),
        "dry_run": bool(dry_run),
        "backup": backup_info,
        "databases": results,
        "applied_total": sum(len(r["applied"]) for r in results),
        "pending_total": sum(len(r["pending"]) for r in results),
        "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


def migrate_targets(targets: list[str | Path], *, dry_run: bool = False,
                    backup: bool = True) -> dict[str, Any]:
    """批量迁移多个数据目录（不存在/重复的跳过，结果汇总）。"""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for t in targets:
        p = Path(t).expanduser()
        key = str(p.resolve()) if p.exists() else str(p)
        if key in seen:
            continue
        seen.add(key)
        if not p.is_dir():
            out.append({"ok": True, "data_dir": str(p), "skipped": "not_found"})
            continue
        try:
            out.append(migrate_data_dir(p, dry_run=dry_run, backup=backup))
        except UpgradeError as exc:
            out.append({"ok": False, "data_dir": str(p), "error": f"{exc.code}: {exc.message}"})
    return {
        "ok": all(bool(t.get("ok")) for t in out),
        "dry_run": bool(dry_run),
        "targets": out,
        "applied_total": sum(int(t.get("applied_total", 0)) for t in out),
        "pending_total": sum(int(t.get("pending_total", 0)) for t in out),
        "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


# ---------------------------------------------------------------- PostgreSQL 迁移（0.1.0）
_PG_EXPECTED_TABLES = [
    "schedules", "subcontrols", "audit_log", "audit_alert_state",
    "listings", "listing_versions", "downloads",
    "activations", "licenses", "license_events",
    "script_keys", "script_blacklist", "script_devices", "script_nonces", "script_sessions",
    "tenants", "api_keys", "usage", "tenant_devices",
    "plans", "cards", "orders", "ledger", "webhook_events",
    "queue_tasks", "agent_bindings",
]


def _pg_list_tables(dsn: str, schema: str = "public") -> list[str]:
    import psycopg

    with psycopg.connect(dsn, connect_timeout=10) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema=%s AND table_type='BASE TABLE' ORDER BY table_name", (schema,))
            return [r[0] for r in cur.fetchall()]


def _pg_current_schema(dsn: str) -> str:
    import psycopg

    with psycopg.connect(dsn, connect_timeout=10) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT current_schema()")
            return str(cur.fetchone()[0] or "public")


def migrate_postgres(dsn: str, *, dry_run: bool = False, backup: bool = True,
                     backup_out: str | Path | None = None, schema: str | None = None) -> dict[str, Any]:
    """PostgreSQL 运行时迁移：先逻辑备份，再让各 store 建表/补列（幂等）。"""
    from phonectl.db import open_db

    if not str(dsn or "").strip():
        raise UpgradeError("no_postgres_dsn", "未配置 PHONECTL_POSTGRES_DSN 或 --postgres")
    try:
        schema = schema or _pg_current_schema(dsn)
        before = _pg_list_tables(dsn, schema)
    except UpgradeError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise UpgradeError("postgres_connect_failed", f"连接 PostgreSQL 失败: {type(exc).__name__}") from exc
    backup_info: dict[str, Any] | None = None
    if not dry_run and backup:
        from phonectl.pg_backup import create_pg_backup

        out = backup_out or (Path.home() / ".cache" / "phonectl" / "backups" /
                             f"pg-backup-{time.strftime('%Y%m%d-%H%M%S')}.zip")
        try:
            backup_info = create_pg_backup(dsn, out, schema=schema)
        except Exception as exc:  # noqa: BLE001
            code = getattr(exc, "code", type(exc).__name__)
            raise UpgradeError("pg_backup_failed", f"迁移前 PostgreSQL 备份失败（{code}）: {exc}") from exc
    errors: list[dict[str, Any]] = []
    if not dry_run:
        db = open_db("postgres", dsn=dsn, backend="postgres")
        factories = [
            "phonectl.scheduler.store:ScheduleStore",
            "phonectl.subcontrols:SubControlStore",
            "services.audit.store:AuditStore",
            "services.market.store:MarketStore",
            "services.licensing.store:LicenseStore",
            "services.licensing.script_store:ScriptStore",
            "services.cloud.tenant_store:TenantStore",
            "services.billing.store:BillingStore",
            "phonectl.agents.queue:TaskQueue",
        ]
        import importlib

        for spec in factories:
            mod, cls = spec.split(":")
            try:
                factory = getattr(importlib.import_module(mod), cls)
                factory(db)
            except Exception as exc:  # noqa: BLE001
                errors.append({"store": cls, "error": f"{type(exc).__name__}: {exc}"})
        db.close()
    try:
        after = _pg_list_tables(dsn, schema)
    except Exception as exc:  # noqa: BLE001
        raise UpgradeError("postgres_connect_failed", f"连接 PostgreSQL 失败: {type(exc).__name__}") from exc
    missing = [t for t in _PG_EXPECTED_TABLES if t not in after]
    return {
        "ok": not errors and (dry_run or not missing),
        "backend": "postgres", "schema": schema, "dry_run": bool(dry_run),
        "tables_before": before, "tables_after": after,
        "missing_tables": missing, "errors": errors,
        "backup": backup_info,
        "applied_total": max(0, len(after) - len(before)),
        "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
