"""备份/恢复与诊断包（M23 稳定性：升级迁移 / 崩溃收集 / 日志打包）。

- backup：打包数据目录中的 SQLite 库（sqlite backup API 一致性快照）、JSON 配置（groups/flows/tenants/ui_templates/templates）
  默认不含 token 与 runs；`--include-token`/`--include-runs` 可选；zip 内附 manifest.json（sha256/size）
- restore：校验 manifest/路径（拒绝绝对路径与 .. 穿越）/sha256 后恢复到目标目录；目标已有冲突文件需 --force
- diag：诊断包 zip（diag.json：版本/环境/数据目录/DB integrity_check/环境变量名存在性；脱敏日志），不含任何秘密值
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import sqlite3
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any

APP_VERSION = "0.1.0"
BACKUP_SCHEMA = 1

_SECRET_KV = re.compile(
    r"(?i)\b(token|api[_-]?key|secret|password|passwd|pwd|authorization|webhook[_-]?secret|script[_-]?key)"
    r"(\s*[=:]\s*)([^\s,;\"']+)")
_PCK = re.compile(r"\bpck_[A-Za-z0-9_]+")
_PCL = re.compile(r"\bPCL1\.[A-Za-z0-9_\-\.]+")
_BEARER = re.compile(r"(?i)\bBearer\s+\S+")
_QUERY_SECRET = re.compile(r"(?i)([?&](?:token|api_key|key|secret)=)[^&#\s]+")


def redact(text: str) -> str:
    """脱敏：键值对秘密、pck_ key、PCL1 token、Bearer、URL 查询串。"""
    s = str(text or "")
    s = _QUERY_SECRET.sub(r"\1***", s)
    s = _PCK.sub("pck_***", s)
    s = _PCL.sub("PCL1.***", s)
    s = _BEARER.sub("Bearer ***", s)
    s = _SECRET_KV.sub(lambda m: f"{m.group(1)}{m.group(2)}***", s)
    return s


class BackupError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _safe_rel(rel: str) -> str:
    rel = str(rel).replace("\\", "/")
    if not rel or rel.startswith("/") or re.match(r"^[A-Za-z]:", rel):
        raise BackupError("unsafe_path", f"非法归档路径: {rel}")
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts) or not parts:
        raise BackupError("unsafe_path", f"非法归档路径: {rel}")
    return "/".join(parts)


def _sqlite_snapshot(src: Path, dst_stream: Any) -> None:
    """用 sqlite backup API 导出一致性快照（支持热库）。"""
    with tempfile.TemporaryDirectory(prefix="phonectl-bak-") as td:
        snap = Path(td) / "snap.db"
        src_conn = sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=30.0)
        try:
            dst_conn = sqlite3.connect(snap)
            try:
                src_conn.backup(dst_conn)
            finally:
                dst_conn.close()
        finally:
            src_conn.close()
        dst_stream.write(snap.read_bytes())


def _collect_backup_files(data_dir: Path, include_token: bool, include_runs: bool) -> list[tuple[str, Path]]:
    out: list[tuple[str, Path]] = []
    if not data_dir.is_dir():
        raise BackupError("data_dir_not_found", f"数据目录不存在: {data_dir}")
    top_files = {"groups.json", "flows.json", "setup.json"}
    for p in sorted(data_dir.iterdir()):
        if not p.is_file():
            continue
        name = p.name
        if p.suffix.lower() in (".db", ".sqlite", ".sqlite3"):
            out.append((name, p))
        elif name in top_files:
            out.append((name, p))
        elif name == "token" and include_token:
            out.append((name, p))
    # 子目录（白名单递归；跳过 runs 除非显式包含）
    subdirs = ["tenants", "ui_templates", "templates"]
    if include_runs:
        subdirs.append("runs")
    for d in subdirs:
        base = data_dir / d
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*")):
            if p.is_file():
                rel = p.relative_to(data_dir).as_posix()
                out.append((rel, p))
    return out


def create_backup(data_dir: str | Path, out_path: str | Path | None = None, *,
                  include_token: bool = False, include_runs: bool = False) -> dict[str, Any]:
    data_dir = Path(data_dir)
    ts = time.strftime("%Y%m%d-%H%M%S")
    out = Path(out_path) if out_path else data_dir / "backups" / f"phonectl-backup-{ts}.zip"
    out.parent.mkdir(parents=True, exist_ok=True)
    entries = _collect_backup_files(data_dir, include_token, include_runs)
    manifest_files: dict[str, dict[str, Any]] = {}
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel, src in entries:
            rel = _safe_rel(rel)
            if src.suffix.lower() in (".db", ".sqlite", ".sqlite3"):
                with tempfile.NamedTemporaryFile(prefix="phonectl-db-", suffix=".db") as tf:
                    _sqlite_snapshot(src, tf)
                    data = Path(tf.name).read_bytes()
            else:
                data = src.read_bytes()
            zf.writestr(rel, data)
            manifest_files[rel] = {"sha256": _sha256_bytes(data), "size": len(data)}
        manifest = {
            "schema": BACKUP_SCHEMA, "app_version": APP_VERSION, "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "include_token": bool(include_token), "include_runs": bool(include_runs),
            "files": manifest_files,
        }
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    try:
        os.chmod(out, 0o600)
    except OSError:
        pass
    return {"ok": True, "archive": str(out), "files": len(manifest_files),
            "bytes": out.stat().st_size, "include_token": bool(include_token),
            "include_runs": bool(include_runs), "created_at": manifest["created_at"]}


def _read_manifest(zf: zipfile.ZipFile) -> dict[str, Any]:
    try:
        raw = zf.read("manifest.json").decode("utf-8")
    except KeyError as exc:
        raise BackupError("missing_manifest", "归档缺少 manifest.json") from exc
    try:
        m = json.loads(raw)
    except Exception as exc:  # noqa: BLE001
        raise BackupError("bad_manifest", f"manifest.json 非法: {exc}") from exc
    if m.get("schema") != BACKUP_SCHEMA or not isinstance(m.get("files"), dict):
        raise BackupError("bad_manifest", "manifest schema 不支持")
    return m


def inspect_backup(archive: str | Path) -> dict[str, Any]:
    p = Path(archive)
    if not p.is_file():
        raise BackupError("archive_not_found", f"归档不存在: {p}")
    try:
        with zipfile.ZipFile(p) as zf:
            m = _read_manifest(zf)
            names = set(zf.namelist())
            files = m.get("files") or {}
            missing = sorted(set(files) - names)
            return {"ok": True, "schema": m.get("schema"), "app_version": m.get("app_version"),
                    "created_at": m.get("created_at"), "include_token": m.get("include_token"),
                    "include_runs": m.get("include_runs"), "files": len(files), "missing": missing}
    except zipfile.BadZipFile as exc:
        raise BackupError("bad_archive", f"不是合法 zip: {exc}") from exc


def restore_backup(archive: str | Path, data_dir: str | Path, *, force: bool = False) -> dict[str, Any]:
    p = Path(archive)
    target = Path(data_dir)
    if not p.is_file():
        raise BackupError("archive_not_found", f"归档不存在: {p}")
    try:
        with zipfile.ZipFile(p) as zf:
            m = _read_manifest(zf)
            names = set(zf.namelist())
            files: dict[str, dict[str, Any]] = m["files"]
            for rel in files:
                _safe_rel(rel)
            for name in names:
                if name == "manifest.json":
                    continue
                _safe_rel(name)
            missing = sorted(set(files) - names)
            if missing:
                raise BackupError("missing_files", f"归档缺少文件: {missing[:5]}")
            # 先整体校验 sha256
            verified: list[tuple[str, bytes]] = []
            for rel, meta in files.items():
                data = zf.read(rel)
                if len(data) != int(meta.get("size", -1)) or _sha256_bytes(data) != meta.get("sha256"):
                    raise BackupError("checksum_mismatch", f"校验失败: {rel}")
                verified.append((rel, data))
            # 冲突检查（不写任何文件前）
            conflicts = []
            for rel, _ in verified:
                dest = target / rel
                if dest.exists():
                    conflicts.append(rel)
            if conflicts and not force:
                raise BackupError("target_not_empty", f"目标已存在 {len(conflicts)} 个文件（如 {conflicts[0]}），需 --force")
            target.mkdir(parents=True, exist_ok=True)
            for rel, data in verified:
                dest = target / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                tmp = dest.with_name(dest.name + ".restore.tmp")
                tmp.write_bytes(data)
                if rel == "token":
                    try:
                        os.chmod(tmp, 0o600)
                    except OSError:
                        pass
                os.replace(tmp, dest)
    except zipfile.BadZipFile as exc:
        raise BackupError("bad_archive", f"不是合法 zip: {exc}") from exc
    return {"ok": True, "archive": str(p), "restored": len(files), "target": str(target),
            "files": sorted(files), "include_token": bool(m.get("include_token")), "force": bool(force)}


def _sqlite_integrity(path: Path) -> dict[str, Any]:
    out = {"path": str(path), "size": path.stat().st_size, "ok": False, "integrity": None, "error": None}
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5.0)
        try:
            row = conn.execute("PRAGMA integrity_check").fetchone()
            res = row[0] if row else None
            out["integrity"] = res
            out["ok"] = res == "ok"
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {exc}"
    return out


def collect_diag(data_dir: str | Path, out_path: str | Path | None = None, *,
                 logs: list[str] | None = None, probe: bool = False, max_log_bytes: int = 200_000) -> dict[str, Any]:
    data_dir = Path(data_dir)
    ts = time.strftime("%Y%m%d-%H%M%S")
    out = Path(out_path) if out_path else data_dir / "diag" / f"phonectl-diag-{ts}.zip"
    out.parent.mkdir(parents=True, exist_ok=True)
    dbs = []
    if data_dir.is_dir():
        for p in sorted(data_dir.rglob("*.db")):
            if p.is_file():
                dbs.append(_sqlite_integrity(p))
    env_names = sorted(k for k in os.environ if k.startswith(("PHONECTL_", "DEEPSEEK_", "IPHONE_USE_")))
    probes: dict[str, Any] = {}
    if probe:
        import socket

        for host, port, label in (("127.0.0.1", 8840, "control"), ("127.0.0.1", 8850, "vision"),
                                  ("127.0.0.1", 18110, "wda"), ("127.0.0.1", 8853, "cloud")):
            try:
                with socket.create_connection((host, port), timeout=0.5):
                    probes[label] = True
            except OSError:
                probes[label] = False
    disk = {}
    try:
        usage = shutil.disk_usage(str(data_dir if data_dir.exists() else Path.home()))
        disk = {"total_gb": round(usage.total / 1e9, 2), "free_gb": round(usage.free / 1e9, 2)}
    except OSError:
        pass
    diag: dict[str, Any] = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"), "app_version": APP_VERSION,
        "python": sys.version.split()[0], "platform": platform.platform(), "machine": platform.machine(),
        "cpu_count": os.cpu_count(), "data_dir": str(data_dir), "data_dir_exists": data_dir.is_dir(),
        "data_dir_writable": os.access(data_dir, os.W_OK) if data_dir.exists() else False,
        "env_present": env_names, "databases": dbs, "disk": disk, "probes": probes,
        "files": sorted(p.name for p in data_dir.iterdir()) if data_dir.is_dir() else [],
    }
    log_paths: list[Path] = []
    for l in logs or []:
        p = Path(l).expanduser()
        if p.is_file():
            log_paths.append(p)
    if data_dir.is_dir():
        for p in sorted(data_dir.glob("*.log"))[:5]:
            if p.is_file() and p not in log_paths:
                log_paths.append(p)
    log_entries = []
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("diag.json", json.dumps(diag, ensure_ascii=False, indent=2))
        for idx, lp in enumerate(log_paths[:5]):
            raw = lp.read_bytes()[-max_log_bytes:]
            text = raw.decode("utf-8", "replace")
            red = redact(text)
            name = f"logs/{idx}-{lp.stem}.log"
            zf.writestr(name, red.encode("utf-8"))
            log_entries.append({"name": name, "source": str(lp), "bytes": len(red.encode("utf-8")), "truncated": lp.stat().st_size > max_log_bytes})
    try:
        os.chmod(out, 0o600)
    except OSError:
        pass
    return {"ok": True, "archive": str(out), "bytes": out.stat().st_size,
            "databases": len(dbs), "db_bad": [d["path"] for d in dbs if not d["ok"]],
            "logs": log_entries, "env_present": env_names}
