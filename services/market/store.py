"""脚本市场最小闭环存储（M23 商业化）：上传 → 审核（approve/reject）→ 下载（计数）/新版本。

SQLite，所有内容按 UTF-8 文本保存；状态：pending → approved / rejected；发布新版本回到 pending 重新审核。
"""
from __future__ import annotations

import hashlib
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any

from phonectl.db import Database, open_db

MAX_CONTENT_BYTES = 256 * 1024
_NAME_RE = re.compile(r"^[A-Za-z0-9_\-\u4e00-\u9fff .]{1,64}$")
_VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._+-]{0,31}$")
_SLUG_RE = re.compile(r"^[A-Za-z0-9_\-]{1,32}$")
_FILENAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_STATUSES = ("pending", "approved", "rejected")


class MarketError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class MarketStore:
    def __init__(self, db_path: "str | Path | Database"):
        self._owns_db = not isinstance(db_path, Database)
        if isinstance(db_path, Database):
            self.db = db_path
            self.db_path = Path("postgres")
        else:
            self.db_path = Path(db_path)
            import os as _os
            self.db = open_db(self.db_path, dsn=_os.environ.get("PHONECTL_MARKET_DSN") or None)
        self._lock = self.db.lock
        self._init()

    def _conn(self):
        return self.db.conn

    def _init(self) -> None:
        with self._lock, self._conn() as c:
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS listings (
                  id TEXT PRIMARY KEY,
                  name TEXT NOT NULL,
                  description TEXT NOT NULL DEFAULT '',
                  category TEXT NOT NULL DEFAULT 'script',
                  version TEXT NOT NULL,
                  content TEXT NOT NULL,
                  filename TEXT NOT NULL DEFAULT 'main.js',
                  lang TEXT NOT NULL DEFAULT 'javascript',
                  sha256 TEXT NOT NULL,
                  price_cents INTEGER NOT NULL DEFAULT 0,
                  author TEXT NOT NULL DEFAULT '',
                  status TEXT NOT NULL DEFAULT 'pending',
                  reject_reason TEXT NOT NULL DEFAULT '',
                  downloads INTEGER NOT NULL DEFAULT 0,
                  created_at REAL NOT NULL,
                  updated_at REAL NOT NULL,
                  reviewed_by TEXT NOT NULL DEFAULT '',
                  reviewed_at REAL,
                  canary_version TEXT NOT NULL DEFAULT '',
                  canary_content TEXT NOT NULL DEFAULT '',
                  canary_sha256 TEXT NOT NULL DEFAULT '',
                  canary_filename TEXT NOT NULL DEFAULT '',
                  canary_changelog TEXT NOT NULL DEFAULT '',
                  canary_percent INTEGER NOT NULL DEFAULT 0,
                  canary_status TEXT NOT NULL DEFAULT '',
                  canary_reject_reason TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS listing_versions (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  listing_id TEXT NOT NULL,
                  version TEXT NOT NULL,
                  content TEXT NOT NULL,
                  sha256 TEXT NOT NULL,
                  changelog TEXT NOT NULL DEFAULT '',
                  created_at REAL NOT NULL,
                  UNIQUE(listing_id, version)
                );
                CREATE TABLE IF NOT EXISTS downloads (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  listing_id TEXT NOT NULL,
                  actor TEXT NOT NULL DEFAULT '',
                  ts REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_listings_status ON listings(status);
                """
            )
        cols = self.db.table_columns("listings")
        with self._lock, self._conn() as c:
            for name, ddl in (
                ("canary_version", "TEXT NOT NULL DEFAULT ''"),
                ("canary_content", "TEXT NOT NULL DEFAULT ''"),
                ("canary_sha256", "TEXT NOT NULL DEFAULT ''"),
                ("canary_filename", "TEXT NOT NULL DEFAULT ''"),
                ("canary_changelog", "TEXT NOT NULL DEFAULT ''"),
                ("canary_percent", "INTEGER NOT NULL DEFAULT 0"),
                ("canary_status", "TEXT NOT NULL DEFAULT ''"),
                ("canary_reject_reason", "TEXT NOT NULL DEFAULT ''"),
            ):
                if name not in cols:  # 旧库迁移：补列
                    c.execute(f"ALTER TABLE listings ADD COLUMN {name} {ddl}")

    # ---- 校验 ----
    @staticmethod
    def _sha(content: str) -> str:
        return hashlib.sha256(content.encode("utf-8")).hexdigest()

    @staticmethod
    def _clean_name(name: str) -> str:
        s = (name or "").strip()
        if not _NAME_RE.match(s):
            raise MarketError("bad_name", "名称需为 1-64 位中文/字母/数字/空格/._-")
        return s

    @staticmethod
    def _clean_version(version: str) -> str:
        s = (version or "").strip()
        if not _VERSION_RE.match(s):
            raise MarketError("bad_version", "版本号格式非法（如 1.0.0）")
        return s

    @staticmethod
    def _clean_content(content: str, extra_check: bool = True) -> str:
        if not isinstance(content, str) or not content.strip():
            raise MarketError("empty_content", "内容不能为空")
        if extra_check and len(content.encode("utf-8")) > MAX_CONTENT_BYTES:
            raise MarketError("content_too_large", f"内容超过 {MAX_CONTENT_BYTES} 字节上限")
        return content

    @staticmethod
    def _clean_filename(filename: str) -> str:
        s = (filename or "main.js").strip() or "main.js"
        if not _FILENAME_RE.match(s):
            raise MarketError("bad_filename", "文件名仅允许字母/数字/._-（≤64）")
        return s

    @staticmethod
    def _clean_category(cat: str) -> str:
        s = (cat or "script").strip() or "script"
        if not _SLUG_RE.match(s):
            raise MarketError("bad_category", "分类仅允许字母/数字/_/-（≤32）")
        return s

    # ---- 写入 ----
    def create_listing(self, name: str, content: str, *, description: str = "", category: str = "script",
                       version: str = "1.0.0", filename: str = "main.js", lang: str = "javascript",
                       price_cents: int = 0, author: str = "") -> dict[str, Any]:
        name = self._clean_name(name)
        version = self._clean_version(version)
        content = self._clean_content(content)
        filename = self._clean_filename(filename)
        category = self._clean_category(category)
        if not isinstance(price_cents, int) or price_cents < 0:
            raise MarketError("bad_price", "price_cents 需为非负整数")
        if len(description or "") > 2000:
            raise MarketError("bad_description", "描述过长（≤2000）")
        lid = "l_" + secrets.token_hex(4)
        sha = self._sha(content)
        now = time.time()
        with self._lock, self._conn() as c:
            c.execute(
                """INSERT INTO listings(id,name,description,category,version,content,filename,lang,sha256,
                   price_cents,author,status,reject_reason,downloads,created_at,updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (lid, name, description or "", category, version, content, filename, lang or "javascript",
                 sha, price_cents, author or "", "pending", "", 0, now, now),
            )
            c.execute(
                "INSERT INTO listing_versions(listing_id,version,content,sha256,changelog,created_at) VALUES(?,?,?,?,?,?)",
                (lid, version, content, sha, "initial", now),
            )
        return self.get_listing(lid, include_versions=True)  # type: ignore[return-value]

    def add_version(self, listing_id: str, content: str, version: str, *, filename: str | None = None,
                    changelog: str = "") -> dict[str, Any]:
        version = self._clean_version(version)
        content = self._clean_content(content)
        cur = self.get_listing(listing_id)
        if cur is None:
            raise MarketError("not_found", "listing 不存在")
        if filename is not None:
            filename = self._clean_filename(filename)
        sha = self._sha(content)
        now = time.time()
        with self._lock, self._conn() as c:
            dup = c.execute("SELECT 1 FROM listing_versions WHERE listing_id=? AND version=?",
                            (listing_id, version)).fetchone()
            if dup:
                raise MarketError("duplicate_version", f"版本 {version} 已存在")
            c.execute(
                "INSERT INTO listing_versions(listing_id,version,content,sha256,changelog,created_at) VALUES(?,?,?,?,?,?)",
                (listing_id, version, content, sha, changelog or "", now),
            )
            if filename:
                c.execute("""UPDATE listings SET version=?, content=?, sha256=?, filename=?, status='pending',
                             reject_reason='', reviewed_by='', reviewed_at=NULL, updated_at=? WHERE id=?""",
                          (version, content, sha, filename, now, listing_id))
            else:
                c.execute("""UPDATE listings SET version=?, content=?, sha256=?, status='pending',
                             reject_reason='', reviewed_by='', reviewed_at=NULL, updated_at=? WHERE id=?""",
                          (version, content, sha, now, listing_id))
        return self.get_listing(listing_id, include_versions=True)  # type: ignore[return-value]

    def review(self, listing_id: str, action: str, *, reason: str = "", reviewer: str = "") -> dict[str, Any]:
        if action not in ("approve", "reject"):
            raise MarketError("bad_action", "action 只能是 approve 或 reject")
        cur = self.get_listing(listing_id)
        if cur is None:
            raise MarketError("not_found", "listing 不存在")
        if cur["status"] != "pending":
            raise MarketError("not_pending", f"当前状态 {cur['status']} 不可审核（仅 pending）")
        now = time.time()
        status = "approved" if action == "approve" else "rejected"
        with self._lock, self._conn() as c:
            c.execute("UPDATE listings SET status=?, reject_reason=?, reviewed_by=?, reviewed_at=?, updated_at=? WHERE id=?",
                      (status, "" if status == "approved" else (reason or "rejected"), reviewer or "", now, now, listing_id))
        return self.get_listing(listing_id)  # type: ignore[return-value]

    def delete_listing(self, listing_id: str) -> bool:
        with self._lock, self._conn() as c:
            cur = c.execute("DELETE FROM listings WHERE id=?", (listing_id,))
            c.execute("DELETE FROM listing_versions WHERE listing_id=?", (listing_id,))
            return cur.rowcount > 0

    # ---- 灰度（canary）与回滚 ----
    @staticmethod
    def bucket(listing_id: str, actor: str) -> int:
        """按 actor 稳定分桶 0..99（同 actor 多次下载命中同一版本）。"""
        h = hashlib.sha256(f"{listing_id}:{actor}".encode("utf-8")).hexdigest()
        return int(h[:8], 16) % 100

    def set_canary(self, listing_id: str, content: str, version: str, *, filename: str | None = None,
                   percent: int = 10, changelog: str = "") -> dict[str, Any]:
        """设置/替换灰度候选版本（需 review_canary approve 后才对 canary_percent% actor 生效）。"""
        version = self._clean_version(version)
        content = self._clean_content(content)
        if filename is not None:
            filename = self._clean_filename(filename)
        if not isinstance(percent, int) or isinstance(percent, bool) or percent < 0 or percent > 100:
            raise MarketError("bad_percent", "percent 需为 0..100 的整数")
        cur = self.get_listing(listing_id)
        if cur is None:
            raise MarketError("not_found", "listing 不存在")
        if version == cur["version"]:
            raise MarketError("same_as_stable", f"灰度版本不能与当前稳定版本 {version} 相同")
        if any(v["version"] == version for v in (cur.get("versions") or [])):
            raise MarketError("duplicate_version", f"版本 {version} 已在版本历史中")
        sha = self._sha(content)
        now = time.time()
        with self._lock, self._conn() as c:
            c.execute(
                """UPDATE listings SET canary_version=?, canary_content=?, canary_sha256=?,
                          canary_filename=?, canary_changelog=?, canary_percent=?, canary_status='pending',
                          canary_reject_reason='', updated_at=? WHERE id=?""",
                (version, content, sha, filename or cur["filename"], changelog or "", percent, now, listing_id))
        return self.get_listing(listing_id, include_versions=True)  # type: ignore[return-value]

    def review_canary(self, listing_id: str, action: str, *, reason: str = "", reviewer: str = "") -> dict[str, Any]:
        if action not in ("approve", "reject"):
            raise MarketError("bad_action", "action 只能是 approve 或 reject")
        cur = self.get_listing(listing_id)
        if cur is None:
            raise MarketError("not_found", "listing 不存在")
        if not cur.get("canary_version"):
            raise MarketError("no_canary", "当前没有灰度候选版本")
        if cur.get("canary_status") != "pending":
            raise MarketError("not_pending", f"灰度候选状态 {cur.get('canary_status')} 不可审核（仅 pending）")
        now = time.time()
        status = "approved" if action == "approve" else "rejected"
        with self._lock, self._conn() as c:
            c.execute(
                """UPDATE listings SET canary_status=?, canary_reject_reason=?, updated_at=? WHERE id=?""",
                (status, "" if status == "approved" else (reason or "rejected"), now, listing_id))
        return self.get_listing(listing_id, include_versions=True)  # type: ignore[return-value]

    def set_canary_percent(self, listing_id: str, percent: int) -> dict[str, Any]:
        if not isinstance(percent, int) or isinstance(percent, bool) or percent < 0 or percent > 100:
            raise MarketError("bad_percent", "percent 需为 0..100 的整数")
        cur = self.get_listing(listing_id)
        if cur is None:
            raise MarketError("not_found", "listing 不存在")
        if not cur.get("canary_version"):
            raise MarketError("no_canary", "当前没有灰度候选版本")
        now = time.time()
        with self._lock, self._conn() as c:
            c.execute("UPDATE listings SET canary_percent=?, updated_at=? WHERE id=?",
                      (percent, now, listing_id))
        return self.get_listing(listing_id, include_versions=True)  # type: ignore[return-value]

    def promote_canary(self, listing_id: str) -> dict[str, Any]:
        """把已审核通过的灰度版本提升为稳定版本（写入版本历史并清空 canary）。"""
        cur = self.get_listing(listing_id)
        if cur is None:
            raise MarketError("not_found", "listing 不存在")
        if not cur.get("canary_version"):
            raise MarketError("no_canary", "当前没有灰度候选版本")
        if cur.get("canary_status") != "approved":
            raise MarketError("canary_not_approved",
                              f"灰度候选需先审核通过（当前 {cur.get('canary_status')}）")
        if any(v["version"] == cur["canary_version"] for v in (cur.get("versions") or [])):
            raise MarketError("duplicate_version", f"版本 {cur['canary_version']} 已在版本历史中")
        now = time.time()
        with self._lock, self._conn() as c:
            c.execute(
                """INSERT INTO listing_versions(listing_id,version,content,sha256,changelog,created_at)
                   VALUES(?,?,?,?,?,?)""",
                (listing_id, cur["canary_version"], cur["canary_content"], cur["canary_sha256"],
                 cur.get("canary_changelog") or "promoted from canary", now))
            c.execute(
                """UPDATE listings SET version=?, content=?, sha256=?, filename=?,
                          status='approved', reject_reason='', reviewed_by=?, reviewed_at=?,
                          canary_version='', canary_content='', canary_sha256='', canary_filename='',
                          canary_changelog='', canary_percent=0, canary_status='',
                          canary_reject_reason='', updated_at=? WHERE id=?""",
                (cur["canary_version"], cur["canary_content"], cur["canary_sha256"],
                 cur.get("canary_filename") or cur["filename"], "canary-promote", now, now, listing_id))
        return self.get_listing(listing_id, include_versions=True)  # type: ignore[return-value]

    def abort_canary(self, listing_id: str) -> dict[str, Any]:
        cur = self.get_listing(listing_id)
        if cur is None:
            raise MarketError("not_found", "listing 不存在")
        now = time.time()
        with self._lock, self._conn() as c:
            c.execute(
                """UPDATE listings SET canary_version='', canary_content='', canary_sha256='',
                          canary_filename='', canary_changelog='', canary_percent=0, canary_status='',
                          canary_reject_reason='', updated_at=? WHERE id=?""", (now, listing_id))
        return self.get_listing(listing_id, include_versions=True)  # type: ignore[return-value]

    def rollback_listing(self, listing_id: str, version: str | None = None) -> dict[str, Any]:
        """回滚到历史版本：默认上一个版本；置为 approved、清空灰度候选；版本历史保留。"""
        cur = self.get_listing(listing_id, include_versions=True)
        if cur is None:
            raise MarketError("not_found", "listing 不存在")
        versions = cur.get("versions") or []
        if version is not None:
            version = self._clean_version(version)
            target = next((v for v in versions if v["version"] == version), None)
            if target is None:
                raise MarketError("bad_version", f"版本 {version} 不在版本历史中")
        else:
            others = [v for v in versions if v["version"] != cur["version"]]
            if not others:
                raise MarketError("no_previous_version", "没有可回滚的其它历史版本")
            target = others[-1]
        with self._lock, self._conn() as c:
            row = c.execute("SELECT version, content, sha256 FROM listing_versions WHERE listing_id=? AND version=?",
                            (listing_id, target["version"])).fetchone()
            if row is None:
                raise MarketError("bad_version", f"版本 {target['version']} 不在版本历史中")
            now = time.time()
            c.execute(
                """UPDATE listings SET version=?, content=?, sha256=?, status='approved', reject_reason='',
                          reviewed_by='rollback', reviewed_at=?, canary_version='', canary_content='',
                          canary_sha256='', canary_filename='', canary_changelog='', canary_percent=0,
                          canary_status='', canary_reject_reason='', updated_at=? WHERE id=?""",
                (row["version"], row["content"], row["sha256"], now, now, listing_id))
        return self.get_listing(listing_id, include_versions=True)  # type: ignore[return-value]

    # ---- 读取/下载 ----
    def _row(self, row: Any, include_content: bool = False) -> dict[str, Any]:
        drop = set() if include_content else {
            "content", "canary_content", "canary_sha256", "canary_filename", "canary_changelog",
            "canary_version", "canary_percent", "canary_status", "canary_reject_reason",
        }
        return {k: row[k] for k in row.keys() if k not in drop}

    def get_listing(self, listing_id: str, *, include_content: bool = True,
                    include_versions: bool = False) -> dict[str, Any] | None:
        with self._lock, self._conn() as c:
            row = c.execute("SELECT * FROM listings WHERE id=?", (listing_id,)).fetchone()
            if row is None:
                return None
            out = self._row(row, include_content=include_content)
            if include_versions:
                vs = c.execute(
                    "SELECT version, sha256, changelog, created_at FROM listing_versions WHERE listing_id=? ORDER BY id",
                    (listing_id,)).fetchall()
                out["versions"] = [dict(v) for v in vs]
            return out

    def list_listings(self, *, status: str | None = None, q: str | None = None, category: str | None = None,
                      limit: int = 50, offset: int = 0) -> dict[str, Any]:
        if status is not None and status not in _STATUSES:
            raise MarketError("bad_status", f"status 只能是 {', '.join(_STATUSES)}")
        where: list[str] = []
        args: list[Any] = []
        if status:
            where.append("status=?")
            args.append(status)
        if category:
            where.append("category=?")
            args.append(category)
        if q:
            where.append("(name LIKE ? OR description LIKE ? OR author LIKE ?)")
            like = f"%{q}%"
            args.extend([like, like, like])
        sql_where = (" WHERE " + " AND ".join(where)) if where else ""
        limit = max(1, min(200, int(limit)))
        offset = max(0, int(offset))
        with self._lock, self._conn() as c:
            total = c.execute(f"SELECT COUNT(*) AS n FROM listings{sql_where}", args).fetchone()["n"]
            rows = c.execute(
                f"SELECT * FROM listings{sql_where} ORDER BY updated_at DESC, created_at DESC LIMIT ? OFFSET ?",
                [*args, limit, offset]).fetchall()
            items = [self._row(r, include_content=False) for r in rows]
        return {"total": int(total), "listings": items, "limit": limit, "offset": offset}

    def download(self, listing_id: str, *, actor: str = "") -> dict[str, Any]:
        """下载：已审核通过才可下；灰度候选审核通过且有 actor 时按稳定分桶分流（返回 channel=canary|stable）。"""
        with self._lock, self._conn() as c:
            row = c.execute("SELECT * FROM listings WHERE id=?", (listing_id,)).fetchone()
            if row is None:
                raise MarketError("not_found", "listing 不存在")
            if row["status"] != "approved":
                raise MarketError("not_approved", f"listing 当前状态 {row['status']}，未通过审核不可下载")
            channel = "stable"
            content, version, sha = row["content"], row["version"], row["sha256"]
            pct = int(row["canary_percent"] or 0)
            if row["canary_status"] == "approved" and row["canary_version"] and pct > 0 and actor:
                if self.bucket(listing_id, actor) < pct:
                    channel, content, version, sha = "canary", row["canary_content"], row["canary_version"], row["canary_sha256"]
            now = time.time()
            c.execute("UPDATE listings SET downloads=downloads+1, updated_at=updated_at WHERE id=?", (listing_id,))
            c.execute("INSERT INTO downloads(listing_id, actor, ts) VALUES(?,?,?)", (listing_id, actor or "", now))
            d = self._row(row, include_content=True)
            d.update({"content": content, "version": version, "sha256": sha, "channel": channel,
                      "downloads": int(row["downloads"]) + 1})
        return d

    def stats(self) -> dict[str, Any]:
        with self._lock, self._conn() as c:
            rows = c.execute("SELECT status, COUNT(*) AS n FROM listings GROUP BY status").fetchall()
            by_status = {r["status"]: r["n"] for r in rows}
            total_dl = c.execute("SELECT COALESCE(SUM(downloads),0) AS n FROM listings").fetchone()["n"]
        return {"total": sum(by_status.values()), "by_status": by_status, "downloads": int(total_dl)}
