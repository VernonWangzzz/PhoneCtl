"""脚本网络验证最小闭环（SQLite）：脚本卡密/激活码 → 启动校验（verify）→ 在线心跳（heartbeat）→ 登出；
支持设备绑定上限、非重复 nonce 防重放、卡密吊销、设备指纹黑名单。

设计要点：
- 卡密明文只在创建时返回一次，库中只存 SHA-256(key) 与末 4 位 tail；
- 会话 token 随机 24 字节 hex，落库带 expires_at（滑动续期），吊销/黑名单会立即停用相关会话；
- 防篡改/防重放 basics 在 HTTP 层：timestamp ±300s + nonce 单次有效 + 可选 HMAC-SHA256 请求签名。
"""
from __future__ import annotations

import hashlib
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from phonectl.db import Database, open_db

KEY_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"  # 去混淆字符 0/O/1/I
NONCE_WINDOW_S = 600.0


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse_iso(s: str) -> datetime:
    return datetime.fromisoformat(str(s).replace("Z", "+00:00")).astimezone(timezone.utc)


class ScriptError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


SCHEMA = """
CREATE TABLE IF NOT EXISTS script_keys (
  key_id TEXT PRIMARY KEY,
  script_id TEXT NOT NULL,
  key_hash TEXT NOT NULL UNIQUE,
  key_tail TEXT NOT NULL DEFAULT '',
  plan TEXT NOT NULL DEFAULT 'basic',
  max_devices INTEGER NOT NULL DEFAULT 1,
  expires_at TEXT NOT NULL DEFAULT '',
  revoked INTEGER NOT NULL DEFAULT 0,
  revoked_at REAL,
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_script_keys_script ON script_keys(script_id);
CREATE TABLE IF NOT EXISTS script_devices (
  key_id TEXT NOT NULL,
  fingerprint TEXT NOT NULL,
  first_seen_at REAL NOT NULL,
  PRIMARY KEY (key_id, fingerprint)
);
CREATE TABLE IF NOT EXISTS script_sessions (
  session_token TEXT PRIMARY KEY,
  script_id TEXT NOT NULL,
  key_id TEXT NOT NULL,
  fingerprint TEXT NOT NULL,
  created_at REAL NOT NULL,
  last_seen_at REAL NOT NULL,
  expires_at REAL NOT NULL,
  active INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_script_sessions_key ON script_sessions(key_id);
CREATE INDEX IF NOT EXISTS idx_script_sessions_fp ON script_sessions(fingerprint);
CREATE TABLE IF NOT EXISTS script_nonces (
  nonce TEXT PRIMARY KEY,
  seen_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS script_blacklist (
  fingerprint TEXT PRIMARY KEY,
  reason TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL
);
"""


class ScriptStore:
    def __init__(self, path: "Path | str | Database"):
        self._owns_db = not isinstance(path, Database)
        if isinstance(path, Database):
            self.db = path
            self.path = Path("postgres")
        else:
            self.path = Path(path)
            import os as _os
            self.db = open_db(self.path, dsn=_os.environ.get("PHONECTL_LICENSE_DSN") or None)
        self._lock = self.db.lock
        self._conn = self.db.conn
        self.db.init_schema(SCHEMA)

    def close(self) -> None:
        if self._owns_db:
            self.db.close()

    # ---- helpers ----
    @staticmethod
    def hash_key(key: str) -> str:
        return hashlib.sha256((key or "").strip().encode("utf-8")).hexdigest()

    @staticmethod
    def gen_key() -> str:
        groups = ["".join(secrets.choice(KEY_ALPHABET) for _ in range(4)) for _ in range(3)]
        return "SK-" + "-".join(groups)

    def _key_row(self, key_id: str) -> Any:
        return self._conn.execute("SELECT * FROM script_keys WHERE key_id=?", (key_id,)).fetchone()

    @staticmethod
    def _pub_key(row: Any) -> dict[str, Any]:
        d = dict(row)
        d.pop("key_hash", None)
        d["revoked"] = bool(d.get("revoked"))
        return d

    @staticmethod
    def _expired(row: Any, now: datetime) -> bool:
        exp = str(row["expires_at"] or "")
        if not exp:
            return False  # 空 = 永久
        try:
            return _parse_iso(exp) <= now
        except Exception:  # noqa: BLE001
            return True

    # ---- 管理端 ----
    def create_key(self, script_id: str, *, plan: str = "basic", days: int | None = 30,
                   expires_at: str | None = None, max_devices: int = 1,
                   key: str | None = None, now: datetime | None = None) -> dict[str, Any]:
        sid = (script_id or "").strip()
        if not sid:
            raise ScriptError("bad_request", "script_id 不能为空")
        if days is not None and expires_at is not None:
            raise ScriptError("bad_request", "days 与 expires_at 只能给一个")
        if int(max_devices) < 1:
            raise ScriptError("bad_request", "max_devices 必须 ≥ 1")
        cur = now or datetime.now(timezone.utc)
        if expires_at is not None:
            try:
                exp = _parse_iso(expires_at)
            except Exception as exc:  # noqa: BLE001
                raise ScriptError("bad_request", f"expires_at 非法: {expires_at!r}") from exc
            if exp <= cur:
                raise ScriptError("bad_request", "expires_at 必须晚于当前时间")
            exp_s = _iso(exp)
        else:
            d = 30 if days is None else int(days)
            if d <= 0:
                raise ScriptError("bad_request", "days 必须 > 0")
            exp_s = _iso(cur + timedelta(days=d))
        plain = (key or "").strip() or self.gen_key()
        if len(plain) < 6:
            raise ScriptError("bad_request", "key 长度至少 6")
        kh = self.hash_key(plain)
        key_id = "sk_" + secrets.token_hex(4)
        with self._lock:
            dup = self._conn.execute("SELECT 1 FROM script_keys WHERE key_hash=?", (kh,)).fetchone()
            if dup:
                raise ScriptError("duplicate_key", "该卡密已存在")
            self._conn.execute(
                """INSERT INTO script_keys(key_id, script_id, key_hash, key_tail, plan, max_devices,
                                            expires_at, revoked, created_at)
                   VALUES(?,?,?,?,?,?,?,0,?)""",
                (key_id, sid, kh, plain[-4:], str(plan or "basic"), int(max_devices), exp_s, cur.timestamp()))
            self._conn.commit()
            row = self._key_row(key_id)
        assert row is not None
        return {"key": plain, "key_id": key_id, "record": self._pub_key(row)}

    def list_keys(self, script_id: str | None = None, *, now: datetime | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if script_id:
                rows = self._conn.execute(
                    "SELECT * FROM script_keys WHERE script_id=? ORDER BY created_at DESC", (script_id,)).fetchall()
            else:
                rows = self._conn.execute("SELECT * FROM script_keys ORDER BY created_at DESC").fetchall()
        cur = now or datetime.now(timezone.utc)
        out = []
        for r in rows:
            d = self._pub_key(r)
            d["expired"] = self._expired(r, cur)
            out.append(d)
        return out

    def revoke_key(self, key_id: str, *, reason: str = "", now: float | None = None) -> dict[str, Any]:
        ts = time.time() if now is None else float(now)
        with self._lock:
            row = self._key_row(key_id)
            if row is None:
                return {"ok": False, "code": "not_found", "message": f"未知卡密 {key_id}"}
            self._conn.execute(
                "UPDATE script_keys SET revoked=1, revoked_at=COALESCE(revoked_at, ?) WHERE key_id=?", (ts, key_id))
            cur = self._conn.execute(
                "UPDATE script_sessions SET active=0 WHERE key_id=? AND active=1", (key_id,))
            self._conn.commit()
        return {"ok": True, "key_id": key_id, "revoked": True, "sessions_closed": cur.rowcount}

    def add_blacklist(self, fingerprint: str, *, reason: str = "", now: float | None = None) -> dict[str, Any]:
        fp = (fingerprint or "").strip()
        if not fp:
            return {"ok": False, "code": "bad_request", "message": "fingerprint 不能为空"}
        ts = time.time() if now is None else float(now)
        with self._lock:
            self._conn.execute(
                """INSERT INTO script_blacklist(fingerprint, reason, created_at) VALUES(?,?,?)
                   ON CONFLICT(fingerprint) DO UPDATE SET reason=excluded.reason""",
                (fp, str(reason or ""), ts))
            cur = self._conn.execute(
                "UPDATE script_sessions SET active=0 WHERE fingerprint=? AND active=1", (fp,))
            self._conn.commit()
        return {"ok": True, "fingerprint": fp, "sessions_closed": cur.rowcount}

    def remove_blacklist(self, fingerprint: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM script_blacklist WHERE fingerprint=?", (fingerprint,))
            self._conn.commit()
            return cur.rowcount > 0

    def list_blacklist(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM script_blacklist ORDER BY created_at DESC").fetchall()
            return [dict(r) for r in rows]

    def list_sessions(self, *, script_id: str | None = None, active_only: bool = False,
                      now: float | None = None) -> list[dict[str, Any]]:
        ts = time.time() if now is None else float(now)
        sql = "SELECT * FROM script_sessions"
        args: list[Any] = []
        conds: list[str] = []
        if script_id:
            conds.append("script_id=?")
            args.append(script_id)
        if active_only:
            conds.append("active=1 AND expires_at>?")
            args.append(ts)
        if conds:
            sql += " WHERE " + " AND ".join(conds)
        sql += " ORDER BY created_at DESC LIMIT 500"
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
            return [dict(r) for r in rows]

    def is_blacklisted(self, fingerprint: str) -> bool:
        with self._lock:
            return self._conn.execute(
                "SELECT 1 FROM script_blacklist WHERE fingerprint=?", (fingerprint,)).fetchone() is not None

    # ---- 客户端校验/心跳/登出 ----
    def verify(self, *, script_id: str, license_key: str, fingerprint: str, nonce: str,
               ttl_s: float = 300.0, now: float | None = None) -> dict[str, Any]:
        """脚本启动校验：卡密 + 设备指纹 + 一次性 nonce → 会话 token。"""
        ts = time.time() if now is None else float(now)
        cur_dt = datetime.fromtimestamp(ts, tz=timezone.utc)
        sid = (script_id or "").strip()
        fp = (fingerprint or "").strip()
        n = (nonce or "").strip()
        if not sid or not fp or not n:
            return {"ok": False, "code": "bad_request", "message": "script_id / fingerprint / nonce 必填"}
        if self.is_blacklisted(fp):
            return {"ok": False, "code": "fingerprint_blacklisted", "message": "设备指纹已拉黑"}
        kh = self.hash_key(license_key)
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM script_keys WHERE key_hash=? AND script_id=?", (kh, sid)).fetchone()
            if row is None:
                return {"ok": False, "code": "invalid_key", "message": "卡密无效或不属于该脚本"}
            if int(row["revoked"]):
                return {"ok": False, "code": "key_revoked", "message": "卡密已吊销"}
            if self._expired(row, cur_dt):
                return {"ok": False, "code": "key_expired", "message": "卡密已过期"}
            # nonce 防重放（窗口内一次性）
            seen = self._conn.execute("SELECT seen_at FROM script_nonces WHERE nonce=?", (n,)).fetchone()
            if seen is not None and (ts - float(seen["seen_at"])) < NONCE_WINDOW_S:
                return {"ok": False, "code": "nonce_replayed", "message": "nonce 已使用（疑似重放）"}
            # 设备数上限
            bound = self._conn.execute(
                "SELECT fingerprint FROM script_devices WHERE key_id=?", (row["key_id"],)).fetchall()
            fps = {r["fingerprint"] for r in bound}
            if fp not in fps and len(fps) >= int(row["max_devices"]):
                return {"ok": False, "code": "device_limit_reached",
                        "message": f"已达设备数上限 {row['max_devices']}", "bound_devices": len(fps)}
            self._conn.execute(
                "INSERT INTO script_devices(key_id, fingerprint, first_seen_at) VALUES(?,?,?) ON CONFLICT(key_id, fingerprint) DO NOTHING",
                (row["key_id"], fp, ts))
            self._conn.execute(
                """INSERT INTO script_nonces(nonce, seen_at) VALUES(?,?)
                   ON CONFLICT(nonce) DO UPDATE SET seen_at=excluded.seen_at""", (n, ts))
            # 清理过期 nonce
            self._conn.execute("DELETE FROM script_nonces WHERE seen_at<?", (ts - NONCE_WINDOW_S * 2,))
            token = secrets.token_hex(24)
            exp = ts + ttl_s
            self._conn.execute(
                """INSERT INTO script_sessions(session_token, script_id, key_id, fingerprint,
                                               created_at, last_seen_at, expires_at, active)
                   VALUES(?,?,?,?,?,?,?,1)""",
                (token, sid, row["key_id"], fp, ts, ts, exp))
            self._conn.commit()
        return {"ok": True, "session_token": token, "expires_at": exp, "ttl_s": ttl_s,
                "key": {"key_id": row["key_id"], "script_id": sid, "plan": row["plan"]},
                "fingerprint": fp}

    def heartbeat(self, *, session_token: str, ttl_s: float = 300.0,
                  now: float | None = None) -> dict[str, Any]:
        ts = time.time() if now is None else float(now)
        token = (session_token or "").strip()
        if not token:
            return {"ok": False, "code": "bad_request", "message": "session_token 必填"}
        with self._lock:
            s = self._conn.execute("SELECT * FROM script_sessions WHERE session_token=?", (token,)).fetchone()
            if s is None:
                return {"ok": False, "code": "session_not_found", "message": "未知会话"}
            if not int(s["active"]):
                return {"ok": False, "code": "session_inactive", "message": "会话已失效（登出/吊销/拉黑）"}
            if float(s["expires_at"]) <= ts:
                self._conn.execute("UPDATE script_sessions SET active=0 WHERE session_token=?", (token,))
                self._conn.commit()
                return {"ok": False, "code": "session_expired", "message": "会话已过期，请重新校验"}
            if self.is_blacklisted(str(s["fingerprint"])):
                self._conn.execute("UPDATE script_sessions SET active=0 WHERE session_token=?", (token,))
                self._conn.commit()
                return {"ok": False, "code": "fingerprint_blacklisted", "message": "设备指纹已拉黑"}
            k = self._key_row(str(s["key_id"]))
            if k is None or int(k["revoked"]):
                self._conn.execute("UPDATE script_sessions SET active=0 WHERE session_token=?", (token,))
                self._conn.commit()
                return {"ok": False, "code": "key_revoked", "message": "卡密已吊销"}
            if self._expired(k, datetime.fromtimestamp(ts, tz=timezone.utc)):
                return {"ok": False, "code": "key_expired", "message": "卡密已过期"}
            exp = ts + ttl_s
            self._conn.execute(
                "UPDATE script_sessions SET last_seen_at=?, expires_at=? WHERE session_token=?",
                (ts, exp, token))
            self._conn.commit()
        return {"ok": True, "expires_at": exp, "ttl_s": ttl_s}

    def logout(self, *, session_token: str) -> dict[str, Any]:
        token = (session_token or "").strip()
        if not token:
            return {"ok": False, "code": "bad_request", "message": "session_token 必填"}
        with self._lock:
            cur = self._conn.execute(
                "UPDATE script_sessions SET active=0 WHERE session_token=? AND active=1", (token,))
            self._conn.commit()
        return {"ok": True, "changed": cur.rowcount > 0}
