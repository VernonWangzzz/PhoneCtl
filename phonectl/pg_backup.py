"""PostgreSQL 逻辑备份/恢复（零外部二进制，psycopg 实现）。

`phonectl db backup/restore` 使用：把指定 schema 下所有表导出为 zip（manifest.json + tables/<name>.json，
每表记录列名与行值，bytes/datetime/Decimal 用标记对象序列化）；恢复时校验 sha256、表/列存在性，
默认要求目标表为空（`force=True` 时 TRUNCATE CASCADE 覆盖），事务内导入并重置 identity/serial 序列。

如实限制：仅数据导出（不导 DDL/索引/视图/约束/触发器/函数）；不做分表并发导出；大表整表 JSON 在内存中，
适合中等规模数据；恢复要求目标 schema 已由各 store 建好表结构。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import time
import zipfile
from datetime import date, datetime, time as dtime
from decimal import Decimal
from pathlib import Path
from typing import Any

from phonectl.backup import BackupError

PG_BACKUP_SCHEMA = 1
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _encode(v: Any) -> Any:
    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    if isinstance(v, (bytes, bytearray, memoryview)):
        return {"__b64__": base64.b64encode(bytes(v)).decode("ascii")}
    if isinstance(v, (datetime, date, dtime)):
        return {"__iso__": v.isoformat()}
    if isinstance(v, Decimal):
        return {"__dec__": str(v)}
    if isinstance(v, (dict, list)):
        return v
    return str(v)


def _decode(v: Any) -> Any:
    if isinstance(v, dict):
        if set(v.keys()) == {"__b64__"}:
            return base64.b64decode(v["__b64__"])
        if set(v.keys()) == {"__iso__"}:
            return v["__iso__"]
        if set(v.keys()) == {"__dec__"}:
            return Decimal(v["__dec__"])
    return v


def _connect(dsn: str):
    try:
        import psycopg
    except ImportError as exc:  # pragma: no cover
        raise BackupError("psycopg_missing", "未安装 psycopg（pip install 'phonectl[postgres]'）") from exc
    try:
        return psycopg.connect(dsn, connect_timeout=10)
    except Exception as exc:  # noqa: BLE001
        raise BackupError("postgres_connect_failed", f"连接 PostgreSQL 失败: {type(exc).__name__}") from exc


def _list_tables(cur: Any, schema: str) -> list[str]:
    cur.execute(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_schema=%s AND table_type='BASE TABLE' ORDER BY table_name", (schema,))
    return [r[0] for r in cur.fetchall()]


def _table_columns(cur: Any, schema: str, table: str) -> list[str]:
    cur.execute(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema=%s AND table_name=%s ORDER BY ordinal_position", (schema, table))
    return [r[0] for r in cur.fetchall()]


def _pg_ident(name: str, what: str = "ident") -> str:
    if not _IDENT.match(str(name) or ""):
        raise BackupError("unsafe_identifier", f"非法 {what}: {name!r}")
    return str(name)


def create_pg_backup(dsn: str, out_path: str | Path | None = None, *, schema: str = "public",
                     tables: list[str] | None = None) -> dict[str, Any]:
    schema = _pg_ident(schema, "schema")
    ts = time.strftime("%Y%m%d-%H%M%S")
    out = Path(out_path) if out_path else Path.cwd() / f"phonectl-pg-backup-{ts}.zip"
    out.parent.mkdir(parents=True, exist_ok=True)
    conn = _connect(dsn)
    manifest_files: dict[str, dict[str, Any]] = {}
    total_rows = 0
    try:
        with conn.cursor() as cur:
            all_tables = _list_tables(cur, schema)
            names = [t for t in all_tables if t in set(tables)] if tables else all_tables
            if tables:
                missing = [t for t in tables if t not in all_tables]
                if missing:
                    raise BackupError("table_not_found", f"schema {schema} 缺少表: {', '.join(missing)}")
            with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
                for t in names:
                    cols = _table_columns(cur, schema, t)
                    sql = 'SELECT ' + ", ".join('"' + c.replace('"', '""') + '"' for c in cols) + \
                          f' FROM "{schema}"."{t}"'
                    cur.execute(sql)
                    rows = [[_encode(v) for v in row] for row in cur.fetchall()]
                    payload = json.dumps({"columns": cols, "rows": rows}, ensure_ascii=False).encode("utf-8")
                    rel = f"tables/{t}.json"
                    zf.writestr(rel, payload)
                    manifest_files[rel] = {"table": t, "sha256": _sha256(payload),
                                           "rows": len(rows), "columns": cols}
                    total_rows += len(rows)
                manifest = {
                    "schema": PG_BACKUP_SCHEMA, "kind": "postgres", "created_at": ts,
                    "pg_schema": schema, "tables": manifest_files, "total_rows": total_rows,
                }
                zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    finally:
        conn.close()
    try:
        os.chmod(out, 0o600)
    except OSError:
        pass
    return {"ok": True, "archive": str(out), "schema": schema, "tables": len(manifest_files),
            "rows": total_rows, "bytes": out.stat().st_size, "created_at": ts}


def restore_pg_backup(archive: str | Path, dsn: str, *, force: bool = False,
                      schema: str | None = None) -> dict[str, Any]:
    archive = Path(archive)
    if not archive.is_file():
        raise BackupError("archive_not_found", f"备份归档不存在: {archive}")
    try:
        zf = zipfile.ZipFile(archive, "r")
    except zipfile.BadZipFile as exc:
        raise BackupError("bad_archive", "不是合法 zip 归档") from exc
    with zf:
        try:
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            raise BackupError("missing_manifest", "归档缺少 manifest.json") from exc
        if manifest.get("kind") != "postgres" or manifest.get("schema") != PG_BACKUP_SCHEMA:
            raise BackupError("bad_manifest", "不支持的后端或备份 schema 版本")
        target_schema = _pg_ident(schema or manifest.get("pg_schema") or "public", "schema")
        tables = manifest.get("tables") or {}
        # 先全量校验 sha256，避免导入一半
        loaded: dict[str, dict[str, Any]] = {}
        for rel, meta in tables.items():
            try:
                raw = zf.read(rel)
            except KeyError as exc:
                raise BackupError("missing_file", f"归档缺少文件: {rel}") from exc
            if _sha256(raw) != meta.get("sha256"):
                raise BackupError("checksum_mismatch", f"sha256 不匹配: {rel}")
            loaded[meta["table"]] = json.loads(raw.decode("utf-8"))
    conn = _connect(dsn)
    restored_rows = 0
    try:
        from psycopg import sql

        with conn.cursor() as cur:
            existing = set(_list_tables(cur, target_schema))
            for t in loaded:
                _pg_ident(t, "table")
                if t not in existing:
                    raise BackupError("table_not_found", f"目标 schema {target_schema} 缺少表: {t}")
                cols_target = set(_table_columns(cur, target_schema, t))
                cols = loaded[t].get("columns") or []
                missing = [c for c in cols if c not in cols_target]
                if missing:
                    raise BackupError("column_missing", f"表 {t} 缺少列: {', '.join(missing)}")
            if force:
                for t in loaded:
                    cur.execute(sql.SQL("TRUNCATE TABLE {}.{} CASCADE").format(
                        sql.Identifier(target_schema), sql.Identifier(t)))
            else:
                for t in loaded:
                    cur.execute(sql.SQL("SELECT COUNT(*) FROM {}.{}").format(
                        sql.Identifier(target_schema), sql.Identifier(t)))
                    n = cur.fetchone()[0]
                    if n:
                        raise BackupError("table_not_empty", f"表 {t} 非空（使用 force=True 覆盖）")
            for t, data in loaded.items():
                cols = data.get("columns") or []
                rows = data.get("rows") or []
                if not cols or not rows:
                    continue
                stmt = sql.SQL("INSERT INTO {}.{} ({}) VALUES ({})").format(
                    sql.Identifier(target_schema), sql.Identifier(t),
                    sql.SQL(", ").join(sql.Identifier(c) for c in cols),
                    sql.SQL(", ").join(sql.Placeholder() for _ in cols))
                cur.executemany(stmt, [[_decode(v) for v in row] for row in rows])
                restored_rows += len(rows)
            # 重置 identity/serial 序列，避免后续插入主键冲突
            for t, data in loaded.items():
                cols = data.get("columns") or []
                if len(cols) != 1:
                    continue
                col = cols[0]
                cur.execute(
                    "SELECT is_identity, column_default FROM information_schema.columns "
                    "WHERE table_schema=%s AND table_name=%s AND column_name=%s",
                    (target_schema, t, col))
                row = cur.fetchone()
                if not row:
                    continue
                is_ident, default = row
                if str(is_ident).upper() != "YES" and not (default and "nextval" in str(default)):
                    continue
                cur.execute(sql.SQL("SELECT MAX({}) FROM {}.{}").format(
                    sql.Identifier(col), sql.Identifier(target_schema), sql.Identifier(t)))
                mx = cur.fetchone()[0]
                if mx is not None:
                    cur.execute("SELECT setval(pg_get_serial_sequence(%s, %s), %s, true)",
                                (f'"{target_schema}"."{t}"', col, int(mx)))
        conn.commit()
    except BackupError:
        conn.rollback()
        raise
    except Exception as exc:  # noqa: BLE001
        conn.rollback()
        raise BackupError("postgres_restore_failed", f"恢复失败: {type(exc).__name__}: {exc}") from exc
    finally:
        conn.close()
    return {"ok": True, "archive": str(archive), "schema": target_schema,
            "tables": len(loaded), "rows": restored_rows, "force": bool(force)}
