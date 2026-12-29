"""License 在线激活/心跳/并发租约存储 + 许可证登记/续期/吊销（SQLite）。"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from phonectl.db import Database, open_db

SCHEMA = """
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


def parse_iso(s: str) -> datetime:
    return datetime.fromisoformat(str(s).replace("Z", "+00:00")).astimezone(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def license_status(row: dict[str, Any], now: datetime | None = None) -> str:
    """revoked / expired / expiring（≤7 天）/ active。"""
    if int(row.get("revoked") or 0):
        return "revoked"
    cur = now or datetime.now(timezone.utc)
    exp = parse_iso(str(row.get("expires_at") or ""))
    if exp <= cur:
        return "expired"
    if exp <= cur + timedelta(days=7):
        return "expiring"
    return "active"


def _row_to_license(row: Any, now: datetime | None = None) -> dict[str, Any]:
    d = dict(row)
    try:
        d["features"] = json.loads(d.get("features") or "[]")
    except Exception:  # noqa: BLE001
        d["features"] = []
    d["revoked"] = bool(d.get("revoked"))
    d["status"] = license_status(d, now)
    return d


class LicenseStore:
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

    def _active_rows(self, jti: str) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM activations WHERE license_jti=? AND active=1 ORDER BY activated_at",
            (jti,)).fetchall()
        return [dict(r) for r in rows]

    def list_active(self, jti: str) -> list[dict[str, Any]]:
        with self._lock:
            return self._active_rows(jti)

    def _live_others(self, jti: str, fingerprint: str, now: float, ttl: float) -> list[dict[str, Any]]:
        rows = self._active_rows(jti)
        cutoff = now - ttl
        return [r for r in rows if r["fingerprint"] != fingerprint and r["last_seen_at"] >= cutoff]

    def activate(
        self,
        *,
        jti: str,
        device_code: str,
        fingerprint: str,
        max_devices: int,
        max_concurrency: int,
        lease_ttl: float = 120.0,
        now: float | None = None,
    ) -> dict[str, Any]:
        """激活一个指纹。返回 {ok, code?, active_devices, max_devices, activation?}。"""
        ts = time.time() if now is None else float(now)
        fp = (fingerprint or "").strip()
        if not fp:
            return {"ok": False, "code": "bad_request", "message": "fingerprint 不能为空"}
        with self._lock:
            rows = self._active_rows(jti)
            existing = next((r for r in rows if r["device_code"] == device_code and r["fingerprint"] == fp), None)
            if existing is None:
                if len(rows) >= int(max_devices):
                    return {"ok": False, "code": "device_limit_reached",
                            "message": f"已达设备数上限 {max_devices}",
                            "active_devices": len(rows), "max_devices": max_devices}
                live_others = [r for r in rows if r["last_seen_at"] >= ts - lease_ttl]
                if len(live_others) >= int(max_concurrency):
                    return {"ok": False, "code": "concurrency_limit_reached",
                            "message": f"已达并发上限 {max_concurrency}（{lease_ttl:.0f}s 租约内 {len(live_others)} 个活跃会话）",
                            "active_devices": len(rows), "max_devices": max_devices,
                            "live_others": len(live_others), "max_concurrency": max_concurrency}
                self._conn.execute(
                    """INSERT INTO activations (license_jti, device_code, fingerprint, activated_at, last_seen_at, active)
                       VALUES (?, ?, ?, ?, ?, 1)
                       ON CONFLICT(license_jti, device_code, fingerprint) DO UPDATE SET
                         activated_at=excluded.activated_at, last_seen_at=excluded.last_seen_at, active=1""",
                    (jti, device_code, fp, ts, ts))
                self._conn.commit()
                rows = self._active_rows(jti)
                kind = "activated"
            else:
                self._conn.execute(
                    """UPDATE activations SET last_seen_at=?, active=1
                       WHERE license_jti=? AND device_code=? AND fingerprint=?""",
                    (ts, jti, device_code, fp))
                self._conn.commit()
                kind = "already_active"
            activation = next(r for r in self._active_rows(jti)
                              if r["device_code"] == device_code and r["fingerprint"] == fp)
        return {"ok": True, "kind": kind, "active_devices": len(rows),
                "max_devices": max_devices, "activation": activation}

    def heartbeat(
        self,
        *,
        jti: str,
        device_code: str,
        fingerprint: str,
        max_concurrency: int,
        lease_ttl: float = 120.0,
        now: float | None = None,
    ) -> dict[str, Any]:
        ts = time.time() if now is None else float(now)
        with self._lock:
            rows = self._active_rows(jti)
            existing = next((r for r in rows if r["device_code"] == device_code and r["fingerprint"] == fingerprint), None)
            if existing is None:
                return {"ok": False, "code": "not_activated", "message": "该指纹未激活"}
            others = [r for r in rows if r["fingerprint"] != fingerprint and r["last_seen_at"] >= ts - lease_ttl]
            if len(others) >= int(max_concurrency):
                return {"ok": False, "code": "concurrency_limit_reached",
                        "message": f"已达并发上限 {max_concurrency}",
                        "live_others": len(others), "max_concurrency": max_concurrency}
            self._conn.execute(
                """UPDATE activations SET last_seen_at=? WHERE license_jti=? AND device_code=? AND fingerprint=?""",
                (ts, jti, device_code, fingerprint))
            self._conn.commit()
            row = self._conn.execute(
                """SELECT * FROM activations WHERE license_jti=? AND device_code=? AND fingerprint=?""",
                (jti, device_code, fingerprint)).fetchone()
            return {"ok": True, "activation": dict(row), "live_others": len(others)}

    def deactivate(self, *, jti: str, device_code: str = "", fingerprint: str = "") -> bool:
        with self._lock:
            if device_code and fingerprint:
                cur = self._conn.execute(
                    "UPDATE activations SET active=0 WHERE license_jti=? AND device_code=? AND fingerprint=?",
                    (jti, device_code, fingerprint))
            elif fingerprint:
                cur = self._conn.execute(
                    "UPDATE activations SET active=0 WHERE license_jti=? AND fingerprint=?", (jti, fingerprint))
            else:
                cur = self._conn.execute(
                    "UPDATE activations SET active=0 WHERE license_jti=?", (jti,))
            self._conn.commit()
            return cur.rowcount > 0

    # ---------- 许可证登记 / 列表 / 续期 / 吊销 ----------

    def _event(self, jti: str, action: str, at: float, detail: str = "") -> None:
        self._conn.execute(
            "INSERT INTO license_events (jti, action, at, detail) VALUES (?, ?, ?, ?)",
            (jti, action, at, detail))

    def record_license(self, payload: dict[str, Any], *, action: str = "issue",
                       now: float | None = None, detail: str = "") -> dict[str, Any]:
        """登记/更新一条许可证（签发或续期时调用）；payload 来自签名 token 的 payload。"""
        ts = time.time() if now is None else float(now)
        jti = str(payload.get("jti") or "").strip()
        if not jti:
            raise ValueError("payload 缺少 jti")
        with self._lock:
            self._conn.execute(
                """INSERT INTO licenses (jti, device_code, plan, features, max_concurrency, max_devices,
                                         issued_at, expires_at, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(jti) DO UPDATE SET
                     device_code=excluded.device_code, plan=excluded.plan, features=excluded.features,
                     max_concurrency=excluded.max_concurrency, max_devices=excluded.max_devices,
                     issued_at=excluded.issued_at, expires_at=excluded.expires_at""",
                (jti, str(payload.get("device_code") or ""), str(payload.get("plan") or "pro"),
                 json.dumps(list(payload.get("features") or []), ensure_ascii=False),
                 int(payload.get("max_concurrency") or 1), int(payload.get("max_devices") or 1),
                 str(payload.get("issued_at") or ""), str(payload.get("expires_at") or ""), ts))
            self._event(jti, action, ts, detail)
            self._conn.commit()
            return self._get_license_locked(jti) or {}

    def _get_license_locked(self, jti: str) -> dict[str, Any] | None:
        row = self._conn.execute("SELECT * FROM licenses WHERE jti=?", (jti,)).fetchone()
        return _row_to_license(row) if row is not None else None

    def get_license(self, jti: str) -> dict[str, Any] | None:
        with self._lock:
            return self._get_license_locked(jti)

    def is_revoked(self, jti: str) -> bool:
        with self._lock:
            row = self._conn.execute("SELECT revoked FROM licenses WHERE jti=?", (jti,)).fetchone()
            return bool(row and int(row["revoked"]))

    def list_licenses(self, *, device_code: str | None = None, status: str | None = None,
                      q: str | None = None, limit: int = 50, offset: int = 0,
                      now: datetime | None = None) -> dict[str, Any]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM licenses ORDER BY created_at DESC, jti").fetchall()
        cur = now or datetime.now(timezone.utc)
        items = [_row_to_license(r, cur) for r in rows]
        if device_code:
            items = [x for x in items if x["device_code"] == device_code]
        if status:
            want = str(status).strip().lower()
            items = [x for x in items if x["status"] == want]
        if q:
            needle = str(q).strip().lower()
            items = [x for x in items
                     if needle in x["jti"].lower() or needle in str(x["device_code"]).lower()
                     or needle in str(x["plan"]).lower()]
        total = len(items)
        lim = max(1, min(int(limit), 500))
        off = max(0, int(offset))
        return {"total": total, "limit": lim, "offset": off, "licenses": items[off:off + lim]}

    def renew_license(self, jti: str, *, days: int | None = None, expires_at: str | None = None,
                      plan: str | None = None, features: list[str] | None = None,
                      max_devices: int | None = None, max_concurrency: int | None = None,
                      now: datetime | None = None) -> dict[str, Any]:
        """续期：从 max(当前到期, now) 起延长 days 天，或直接指定 expires_at；可顺带改套餐/配额。

        返回 {ok, code?, message?, license?, token_payload?}；token_payload 仅含签发所需字段（由调用方重签）。
        """
        cur_dt = now or datetime.now(timezone.utc)
        ts = cur_dt.timestamp()
        with self._lock:
            row = self._get_license_locked(jti)
            if row is None:
                return {"ok": False, "code": "not_found", "message": f"未知许可证 {jti}"}
            if row["revoked"]:
                return {"ok": False, "code": "revoked", "message": "许可证已吊销，不能续期"}
            if expires_at is not None and days is not None:
                return {"ok": False, "code": "bad_request", "message": "days 与 expires_at 只能给一个"}
            try:
                cur_exp = parse_iso(row["expires_at"])
            except Exception:  # noqa: BLE001
                cur_exp = cur_dt
            if expires_at is not None:
                try:
                    new_exp = parse_iso(expires_at)
                except Exception:  # noqa: BLE001
                    return {"ok": False, "code": "bad_request", "message": f"expires_at 非法: {expires_at!r}"}
            else:
                d = 30 if days is None else int(days)
                if d <= 0:
                    return {"ok": False, "code": "bad_request", "message": "days 必须 > 0"}
                new_exp = max(cur_exp, cur_dt) + timedelta(days=d)
            if new_exp <= cur_dt:
                return {"ok": False, "code": "bad_request", "message": "新的 expires_at 必须晚于当前时间"}
            new_plan = str(plan) if plan else row["plan"]
            new_features = list(features) if features is not None else list(row["features"])
            new_md = int(max_devices) if max_devices is not None else int(row["max_devices"])
            new_mc = int(max_concurrency) if max_concurrency is not None else int(row["max_concurrency"])
            if new_md < 1 or new_mc < 1:
                return {"ok": False, "code": "bad_request", "message": "max_devices/max_concurrency 必须 ≥1"}
            self._conn.execute(
                """UPDATE licenses SET plan=?, features=?, max_devices=?, max_concurrency=?,
                                        expires_at=?, issued_at=?, renewed_count=renewed_count+1,
                                        last_renewed_at=?
                   WHERE jti=?""",
                (new_plan, json.dumps(new_features, ensure_ascii=False), new_md, new_mc,
                 iso(new_exp), iso(cur_dt), ts, jti))
            self._event(jti, "renew", ts, f"expires_at={iso(new_exp)}")
            self._conn.commit()
            lic = self._get_license_locked(jti)
        assert lic is not None
        token_payload = {
            "jti": jti, "device_code": lic["device_code"], "plan": lic["plan"],
            "features": lic["features"], "max_devices": lic["max_devices"],
            "max_concurrency": lic["max_concurrency"], "expires_at": lic["expires_at"],
            "issued_at": lic["issued_at"],
        }
        return {"ok": True, "license": lic, "token_payload": token_payload}

    def revoke_license(self, jti: str, *, reason: str = "", now: float | datetime | None = None) -> dict[str, Any]:
        """吊销：标记 revoked 并停用该 jti 的全部激活（释放设备/并发槽位）。"""
        if isinstance(now, datetime):
            ts = now.timestamp()
        else:
            ts = time.time() if now is None else float(now)
        with self._lock:
            row = self._conn.execute("SELECT revoked FROM licenses WHERE jti=?", (jti,)).fetchone()
            if row is None:
                return {"ok": False, "code": "not_found", "message": f"未知许可证 {jti}"}
            newly = not bool(int(row["revoked"]))
            self._conn.execute(
                "UPDATE licenses SET revoked=1, revoked_at=COALESCE(revoked_at, ?), revoke_reason=? WHERE jti=?",
                (ts, str(reason or ""), jti))
            cur = self._conn.execute("UPDATE activations SET active=0 WHERE license_jti=?", (jti,))
            if newly:
                self._event(jti, "revoke", ts, str(reason or ""))
            self._conn.commit()
            return {"ok": True, "changed": newly, "jti": jti, "deactivated": cur.rowcount}

    def license_events(self, jti: str, *, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT jti, action, at, detail FROM license_events WHERE jti=? ORDER BY id DESC LIMIT ?",
                (jti, max(1, min(int(limit), 200)))).fetchall()
            return [dict(r) for r in rows]
