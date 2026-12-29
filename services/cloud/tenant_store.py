"""云控多租户存储（M22）：租户 / API Key / 每日用量配额（SQLite 默认 / PostgreSQL 可选）。

- API Key 明文只在创建时返回一次，库里仅存 SHA-256 哈希与 key_id/prefix。
- Key 格式：`pck_<key_id>_<secret>`；校验支持 revoked/未知 key。
- 角色：admin / operator / viewer；scopes 为字符串列表（如 devices,flows,scripts,ai）。
- 用量：usage(tenant_id, day, tasks, device_seconds, updated_at)，可按 max_tasks_per_day 限制。
"""
from __future__ import annotations

import hashlib
import json
import secrets
import os
import threading
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from phonectl.db import Database, IntegrityError, open_db

ROLES = ("admin", "operator", "viewer")
KNOWN_REMOTE_METHODS = (
    "list_devices", "observe", "find", "tap_text", "tap_xy", "swipe",
    "type_text", "wait_text", "screenshot", "flows_list", "run_flow",
)
SCHEMA = """
CREATE TABLE IF NOT EXISTS tenants (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  plan TEXT NOT NULL DEFAULT 'pro',
  max_devices INTEGER NOT NULL DEFAULT 5,
  max_concurrency INTEGER NOT NULL DEFAULT 1,
  max_tasks_per_day INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL,
  disabled INTEGER NOT NULL DEFAULT 0,
  remote_methods TEXT,
  expires_at REAL
);
CREATE TABLE IF NOT EXISTS api_keys (
  key_id TEXT PRIMARY KEY,
  tenant_id TEXT NOT NULL,
  key_hash TEXT NOT NULL UNIQUE,
  key_prefix TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'operator',
  scopes TEXT NOT NULL DEFAULT '[]',
  created_at REAL NOT NULL,
  last_used_at REAL,
  revoked_at REAL
);
CREATE INDEX IF NOT EXISTS idx_keys_tenant ON api_keys(tenant_id);
CREATE TABLE IF NOT EXISTS usage (
  tenant_id TEXT NOT NULL,
  day TEXT NOT NULL,
  tasks INTEGER NOT NULL DEFAULT 0,
  device_seconds REAL NOT NULL DEFAULT 0,
  updated_at REAL NOT NULL,
  PRIMARY KEY (tenant_id, day)
);
CREATE TABLE IF NOT EXISTS tenant_devices (
  tenant_id TEXT NOT NULL,
  device_id TEXT NOT NULL,
  created_at REAL NOT NULL,
  PRIMARY KEY (tenant_id, device_id)
);
CREATE INDEX IF NOT EXISTS idx_tdev_device ON tenant_devices(device_id);
CREATE TABLE IF NOT EXISTS leases (
  lease_id TEXT PRIMARY KEY,
  tenant_id TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  expires_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_leases_tenant ON leases(tenant_id);
CREATE TABLE IF NOT EXISTS remote_agents (
  tenant_id TEXT NOT NULL,
  agent_id TEXT NOT NULL,
  created_at REAL NOT NULL,
  PRIMARY KEY (tenant_id, agent_id)
);
"""


class TenantError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _utc_day(now: float | None = None) -> str:
    ts = datetime.now(timezone.utc) if now is None else datetime.fromtimestamp(now, tz=timezone.utc)
    return ts.date().isoformat()


def _hash_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


class TenantStore:
    def __init__(self, path: "Path | str | Database"):
        self._owns_db = not isinstance(path, Database)
        if isinstance(path, Database):
            self.db = path
            self.path = Path("postgres")
        else:
            self.path = Path(path)
            self.db = open_db(self.path, dsn=os.environ.get("PHONECTL_CLOUD_DSN") or None)
        self._lock = self.db.lock
        self._conn = self.db.conn
        self.db.init_schema(SCHEMA)
        with self._lock:
            cols = self.db.table_columns("tenants")
            if "remote_methods" not in cols:
                self._conn.execute("ALTER TABLE tenants ADD COLUMN remote_methods TEXT")
            if "expires_at" not in cols:
                self._conn.execute("ALTER TABLE tenants ADD COLUMN expires_at REAL")
            self._conn.commit()

    def close(self) -> None:
        if self._owns_db:
            self.db.close()

    # ---- 租户 ----
    @staticmethod
    def _tenant(row: Any) -> dict[str, Any]:
        d = dict(row)
        d["disabled"] = bool(d.get("disabled"))
        d["expires_at"] = float(d["expires_at"]) if d.get("expires_at") is not None else None
        d["expired"] = bool(d["expires_at"] is not None and datetime.now(timezone.utc).timestamp() >= d["expires_at"])
        raw = d.get("remote_methods")
        if raw is None:
            d["remote_methods"] = None
        else:
            try:
                parsed = json.loads(raw)
                d["remote_methods"] = [str(x) for x in parsed] if isinstance(parsed, list) else None
            except Exception:  # noqa: BLE001
                d["remote_methods"] = None
        return d

    @staticmethod
    def _normalize_remote_methods(methods: Any) -> list[str] | None:
        """None 表示使用服务端默认白名单；list 必须全部是已知远程方法名。"""
        if methods is None:
            return None
        if isinstance(methods, str):
            methods = [x.strip() for x in methods.split(",") if x.strip()]
        if not isinstance(methods, (list, tuple)):
            raise TenantError("bad_remote_methods", "remote_methods 必须是方法名列表")
        out = list(dict.fromkeys(str(x).strip() for x in methods if str(x).strip()))
        bad = [m for m in out if m not in KNOWN_REMOTE_METHODS]
        if bad:
            raise TenantError("bad_remote_methods", f"未知远程方法: {', '.join(bad)}")
        return out

    def create_tenant(self, name: str, *, plan: str = "pro", max_devices: int = 5,
                      max_concurrency: int = 1, max_tasks_per_day: int = 0,
                      remote_methods: Any = None) -> dict[str, Any]:
        name = (name or "").strip()
        if not name or len(name) > 64:
            raise TenantError("bad_name", "租户名必须 1-64 字符")
        if max_devices < 1 or max_concurrency < 1 or max_tasks_per_day < 0:
            raise TenantError("bad_quota", "max_devices/max_concurrency 需 >=1，max_tasks_per_day 需 >=0")
        rm = self._normalize_remote_methods(remote_methods)
        now = datetime.now(timezone.utc).timestamp()
        tid = "t_" + secrets.token_hex(4)
        with self._lock:
            try:
                self._conn.execute(
                    "INSERT INTO tenants (id, name, plan, max_devices, max_concurrency, max_tasks_per_day, created_at, disabled, remote_methods) VALUES (?,?,?,?,?,?,?,0,?)",
                    (tid, name, plan, int(max_devices), int(max_concurrency), int(max_tasks_per_day), now,
                     json.dumps(rm) if rm is not None else None))
            except IntegrityError as exc:
                self._conn.rollback()
                raise TenantError("duplicate_name", f"租户名已存在: {name}") from exc
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM tenants WHERE id=?", (tid,)).fetchone()
        return self._tenant(row)

    def get_tenant(self, tenant_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM tenants WHERE id=?", (tenant_id,)).fetchone()
        return self._tenant(row) if row else None

    def list_tenants(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM tenants ORDER BY created_at, id").fetchall()
        return [self._tenant(r) for r in rows]

    def update_tenant(self, tenant_id: str, *, plan: str | None = None, max_devices: int | None = None,
                      max_concurrency: int | None = None, max_tasks_per_day: int | None = None,
                      disabled: bool | None = None, remote_methods: Any = "__UNSET__",
                      expires_at: Any = "__UNSET__") -> dict[str, Any]:
        t = self.get_tenant(tenant_id)
        if t is None:
            raise TenantError("not_found", f"租户不存在: {tenant_id}")
        vals = {"plan": plan if plan is not None else t["plan"],
                "max_devices": max_devices if max_devices is not None else t["max_devices"],
                "max_concurrency": max_concurrency if max_concurrency is not None else t["max_concurrency"],
                "max_tasks_per_day": max_tasks_per_day if max_tasks_per_day is not None else t["max_tasks_per_day"],
                "disabled": int(disabled if disabled is not None else t["disabled"])}
        if vals["max_devices"] < 1 or vals["max_concurrency"] < 1 or vals["max_tasks_per_day"] < 0:
            raise TenantError("bad_quota", "配额不合法")
        if remote_methods == "__UNSET__":
            rm = t.get("remote_methods")
        else:
            rm = self._normalize_remote_methods(remote_methods)
        if expires_at == "__UNSET__":
            exp = t.get("expires_at")
        else:
            exp = None if expires_at is None else float(expires_at)
        with self._lock:
            self._conn.execute(
                "UPDATE tenants SET plan=?, max_devices=?, max_concurrency=?, max_tasks_per_day=?, disabled=?, remote_methods=?, expires_at=? WHERE id=?",
                (vals["plan"], int(vals["max_devices"]), int(vals["max_concurrency"]),
                 int(vals["max_tasks_per_day"]), int(vals["disabled"]),
                 json.dumps(rm) if rm is not None else None, exp, tenant_id))
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM tenants WHERE id=?", (tenant_id,)).fetchone()
        return self._tenant(row)

    def delete_tenant(self, tenant_id: str) -> bool:
        with self._lock:
            self._conn.execute("DELETE FROM api_keys WHERE tenant_id=?", (tenant_id,))
            self._conn.execute("DELETE FROM tenant_devices WHERE tenant_id=?", (tenant_id,))
            self._conn.execute("DELETE FROM leases WHERE tenant_id=?", (tenant_id,))
            self._conn.execute("DELETE FROM remote_agents WHERE tenant_id=?", (tenant_id,))
            cur = self._conn.execute("DELETE FROM tenants WHERE id=?", (tenant_id,))
            self._conn.commit()
            return cur.rowcount > 0

    # ---- 远程 agent 归属（跨机群控节点）----
    def bind_remote_agent(self, tenant_id: str, agent_id: str) -> dict[str, Any]:
        agent_id = (agent_id or "").strip()
        if not agent_id or len(agent_id) > 128:
            raise TenantError("bad_remote_agent", "agent_id 必须 1-128 字符")
        if self.get_tenant(tenant_id) is None:
            raise TenantError("not_found", f"租户不存在: {tenant_id}")
        now = datetime.now(timezone.utc).timestamp()
        with self._lock:
            self._conn.execute(
                "INSERT INTO remote_agents (tenant_id, agent_id, created_at) VALUES (?,?,?) ON CONFLICT(tenant_id, agent_id) DO NOTHING",
                (tenant_id, agent_id, now))
            self._conn.commit()
        return {"tenant_id": tenant_id, "agent_id": agent_id, "created_at": now}

    def unbind_remote_agent(self, tenant_id: str, agent_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM remote_agents WHERE tenant_id=? AND agent_id=?", (tenant_id, agent_id))
            self._conn.commit()
            return cur.rowcount > 0

    def list_remote_agents(self, tenant_id: str) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT agent_id FROM remote_agents WHERE tenant_id=? ORDER BY created_at, agent_id",
                (tenant_id,)).fetchall()
        return [r["agent_id"] for r in rows]

    def tenant_has_remote_agent(self, tenant_id: str, agent_id: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM remote_agents WHERE tenant_id=? AND agent_id=?", (tenant_id, agent_id)).fetchone()
        return row is not None

    # ---- 并发租约（SQLite，跨进程/多 worker 共享；TTL 到期自动释放）----
    def _purge_expired_leases(self, now: float) -> None:
        self._conn.execute("DELETE FROM leases WHERE expires_at <= ?", (now,))

    def acquire_lease(self, tenant_id: str, *, kind: str = "", ttl: float = 900.0,
                      now: float | None = None, lease_id: str | None = None) -> dict[str, Any]:
        ts = datetime.now(timezone.utc).timestamp() if now is None else float(now)
        t = self.get_tenant(tenant_id)
        if t is None:
            return {"ok": False, "code": "not_found", "message": f"租户不存在: {tenant_id}"}
        if t.get("disabled"):
            return {"ok": False, "code": "disabled", "message": "租户已停用"}
        if t.get("expired"):
            return {"ok": False, "code": "expired", "message": "租户已到期"}
        limit = int(t.get("max_concurrency") or 0)
        lid = lease_id or ("ls_" + secrets.token_hex(8))
        with self._lock:
            pg = self.db.backend == "postgres"
            try:
                if pg:
                    # 事务内锁租户行，保证多副本/多连接下并发额度判断准确
                    self._conn.execute("SELECT id FROM tenants WHERE id=? FOR UPDATE", (tenant_id,)).fetchone()
                self._purge_expired_leases(ts)
                cnt = int(self._conn.execute(
                    "SELECT COUNT(*) AS n FROM leases WHERE tenant_id=?", (tenant_id,)).fetchone()["n"])
                if limit > 0 and cnt >= limit:
                    if pg:
                        self._conn.commit()
                    return {"ok": False, "code": "concurrency_limit_reached", "active": cnt,
                            "limit": limit, "message": f"已达并发上限 {limit}"}
                self._conn.execute(
                    "INSERT INTO leases (lease_id, tenant_id, kind, created_at, expires_at) VALUES (?,?,?,?,?)",
                    (lid, tenant_id, kind, ts, ts + float(ttl)))
                self._conn.commit()
                return {"ok": True, "lease_id": lid, "active": cnt + 1, "limit": limit,
                        "expires_at": ts + float(ttl)}
            except Exception:
                if pg:
                    self._conn.rollback()
                raise

    def renew_lease(self, lease_id: str, *, ttl: float = 900.0, now: float | None = None) -> bool:
        ts = datetime.now(timezone.utc).timestamp() if now is None else float(now)
        with self._lock:
            self._purge_expired_leases(ts)
            cur = self._conn.execute(
                "UPDATE leases SET expires_at=? WHERE lease_id=?", (ts + float(ttl), lease_id))
            self._conn.commit()
            return cur.rowcount > 0

    def release_lease(self, lease_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM leases WHERE lease_id=?", (lease_id,))
            self._conn.commit()
            return cur.rowcount > 0

    def active_leases(self, tenant_id: str, *, now: float | None = None) -> list[dict[str, Any]]:
        ts = datetime.now(timezone.utc).timestamp() if now is None else float(now)
        with self._lock:
            self._purge_expired_leases(ts)
            rows = self._conn.execute(
                "SELECT * FROM leases WHERE tenant_id=? ORDER BY created_at", (tenant_id,)).fetchall()
            self._conn.commit()
        return [dict(r) for r in rows]

    # ---- 设备归属 ----
    def bind_device(self, tenant_id: str, device_id: str) -> dict[str, Any]:
        device_id = (device_id or "").strip()
        if not device_id or len(device_id) > 128:
            raise TenantError("bad_device", "device_id 必须 1-128 字符")
        t = self.get_tenant(tenant_id)
        if t is None:
            raise TenantError("not_found", f"租户不存在: {tenant_id}")
        now = datetime.now(timezone.utc).timestamp()
        with self._lock:
            existing = self._conn.execute(
                "SELECT created_at FROM tenant_devices WHERE tenant_id=? AND device_id=?",
                (tenant_id, device_id)).fetchone()
            if existing is not None:
                return {"tenant_id": tenant_id, "device_id": device_id, "created_at": existing["created_at"]}
            cnt = int(self._conn.execute(
                "SELECT COUNT(*) AS n FROM tenant_devices WHERE tenant_id=?", (tenant_id,)).fetchone()["n"])
            limit = int(t.get("max_devices") or 1)
            if cnt >= limit:
                raise TenantError("device_limit", f"租户设备数已达上限 {limit}")
            self._conn.execute(
                "INSERT INTO tenant_devices (tenant_id, device_id, created_at) VALUES (?,?,?) ON CONFLICT(tenant_id, device_id) DO NOTHING",
                (tenant_id, device_id, now))
            self._conn.commit()
        return {"tenant_id": tenant_id, "device_id": device_id, "created_at": now}

    def unbind_device(self, tenant_id: str, device_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM tenant_devices WHERE tenant_id=? AND device_id=?", (tenant_id, device_id))
            self._conn.commit()
            return cur.rowcount > 0

    def list_tenant_devices(self, tenant_id: str) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT device_id FROM tenant_devices WHERE tenant_id=? ORDER BY created_at, device_id",
                (tenant_id,)).fetchall()
        return [r["device_id"] for r in rows]

    def reconcile_limits(self, tenant_id: str) -> dict[str, Any]:
        """按租户当前 max_devices 裁剪绑定设备：保留最早绑定，解绑超出部分。"""
        t = self.get_tenant(tenant_id)
        if t is None:
            raise TenantError("not_found", f"租户不存在: {tenant_id}")
        limit = max(1, int(t.get("max_devices") or 1))
        with self._lock:
            rows = self._conn.execute(
                "SELECT device_id FROM tenant_devices WHERE tenant_id=? ORDER BY created_at, device_id",
                (tenant_id,)).fetchall()
            ids = [r["device_id"] for r in rows]
            keep, remove = ids[:limit], ids[limit:]
            if remove:
                self._conn.executemany(
                    "DELETE FROM tenant_devices WHERE tenant_id=? AND device_id=?",
                    [(tenant_id, d) for d in remove])
                self._conn.commit()
        return {"tenant": self.get_tenant(tenant_id), "kept": keep, "trimmed": remove}

    def tenant_has_device(self, tenant_id: str, device_id: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM tenant_devices WHERE tenant_id=? AND device_id=?", (tenant_id, device_id)).fetchone()
        return row is not None

    # ---- API Keys ----
    def create_key(self, tenant_id: str, *, role: str = "operator", scopes: list[str] | None = None) -> dict[str, Any]:
        if role not in ROLES:
            raise TenantError("bad_role", f"角色只能是 {', '.join(ROLES)}")
        if self.get_tenant(tenant_id) is None:
            raise TenantError("not_found", f"租户不存在: {tenant_id}")
        sc = list(dict.fromkeys(str(s).strip() for s in (scopes or []) if str(s).strip()))
        key_id = secrets.token_hex(4)
        secret = secrets.token_urlsafe(24)
        key = f"pck_{key_id}_{secret}"
        prefix = f"pck_{key_id}_"
        now = datetime.now(timezone.utc).timestamp()
        with self._lock:
            self._conn.execute(
                "INSERT INTO api_keys (key_id, tenant_id, key_hash, key_prefix, role, scopes, created_at) VALUES (?,?,?,?,?,?,?)",
                (key_id, tenant_id, _hash_key(key), prefix, role, json.dumps(sc, ensure_ascii=False), now))
            self._conn.commit()
        return {"key_id": key_id, "key": key, "key_prefix": prefix, "tenant_id": tenant_id,
                "role": role, "scopes": sc, "created_at": now}

    def list_keys(self, tenant_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM api_keys WHERE tenant_id=? ORDER BY created_at", (tenant_id,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d.pop("key_hash", None)
            try:
                d["scopes"] = json.loads(d.get("scopes") or "[]")
            except Exception:  # noqa: BLE001
                d["scopes"] = []
            d["revoked"] = d.get("revoked_at") is not None
            out.append(d)
        return out

    def revoke_key(self, key_id: str) -> bool:
        now = datetime.now(timezone.utc).timestamp()
        with self._lock:
            cur = self._conn.execute(
                "UPDATE api_keys SET revoked_at=? WHERE key_id=? AND revoked_at IS NULL", (now, key_id))
            self._conn.commit()
            return cur.rowcount > 0

    def verify_key(self, key: str) -> dict[str, Any] | None:
        """校验 API Key；成功返回 {tenant, key_id, role, scopes, key_prefix} 并更新 last_used_at。"""
        key = (key or "").strip()
        if not key.startswith("pck_") or key.count("_") < 2:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM api_keys WHERE key_hash=?", (_hash_key(key),)).fetchone()
            if row is None or row["revoked_at"] is not None:
                return None
            trow = self._conn.execute("SELECT * FROM tenants WHERE id=?", (row["tenant_id"],)).fetchone()
            if trow is None or trow["disabled"]:
                return None
            now = datetime.now(timezone.utc).timestamp()
            if trow["expires_at"] is not None and now >= float(trow["expires_at"]):
                return None
            self._conn.execute("UPDATE api_keys SET last_used_at=? WHERE key_id=?", (now, row["key_id"]))
            self._conn.commit()
            try:
                scopes = json.loads(row["scopes"] or "[]")
            except Exception:  # noqa: BLE001
                scopes = []
            return {"tenant": self._tenant(trow), "key_id": row["key_id"], "role": row["role"],
                    "scopes": scopes, "key_prefix": row["key_prefix"], "last_used_at": now}

    # ---- 用量/配额 ----
    def record_usage(self, tenant_id: str, *, tasks: int = 0, device_seconds: float = 0.0,
                     day: str | None = None, now: float | None = None) -> dict[str, Any]:
        if self.get_tenant(tenant_id) is None:
            raise TenantError("not_found", f"租户不存在: {tenant_id}")
        if tasks < 0 or device_seconds < 0:
            raise TenantError("bad_usage", "tasks/device_seconds 不能为负")
        d = day or _utc_day(now)
        ts = datetime.now(timezone.utc).timestamp() if now is None else float(now)
        with self._lock:
            self._conn.execute(
                """INSERT INTO usage (tenant_id, day, tasks, device_seconds, updated_at) VALUES (?,?,?,?,?)
                   ON CONFLICT(tenant_id, day) DO UPDATE SET
                     tasks = usage.tasks + excluded.tasks,
                     device_seconds = usage.device_seconds + excluded.device_seconds,
                     updated_at = excluded.updated_at""",
                (tenant_id, d, int(tasks), float(device_seconds), ts))
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM usage WHERE tenant_id=? AND day=?", (tenant_id, d)).fetchone()
        return dict(row)

    def get_usage(self, tenant_id: str, *, day: str | None = None, now: float | None = None) -> dict[str, Any]:
        d = day or _utc_day(now)
        with self._lock:
            row = self._conn.execute("SELECT * FROM usage WHERE tenant_id=? AND day=?", (tenant_id, d)).fetchone()
        if row:
            return dict(row)
        return {"tenant_id": tenant_id, "day": d, "tasks": 0, "device_seconds": 0.0, "updated_at": None}

    def check_task_allowed(self, tenant_id: str, *, extra_tasks: int = 1,
                           day: str | None = None, now: float | None = None) -> tuple[bool, dict[str, Any]]:
        """返回 (allowed, info)；max_tasks_per_day=0 表示不限。"""
        t = self.get_tenant(tenant_id)
        if t is None:
            raise TenantError("not_found", f"租户不存在: {tenant_id}")
        u = self.get_usage(tenant_id, day=day, now=now)
        limit = int(t.get("max_tasks_per_day") or 0)
        used = int(u["tasks"]) + int(extra_tasks)
        allowed = True if limit <= 0 else used <= limit
        return allowed, {"day": u["day"], "used": int(u["tasks"]), "limit": limit,
                         "requested": int(extra_tasks), "remaining": (max(limit - int(u["tasks"]), 0) if limit > 0 else None)}


class LeaseKeeper:
    """后台自动续租：每 interval 秒 renew 一次，stop 时终止线程。

    用于长任务（flow run / chat / 群控 / 调度任务）超过 lease TTL 时保持租约有效。
    """

    def __init__(self, store: TenantStore, lease_id: str, *, ttl: float = 900.0,
                 interval: float | None = None, name: str = "lease-keeper"):
        self.store = store
        self.lease_id = lease_id
        self.ttl = float(ttl)
        self.interval = float(interval if interval is not None else max(self.ttl / 3.0, 0.05))
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True, name=name)
        self.renewals = 0
        self.lost = False

    def start(self) -> "LeaseKeeper":
        self._thread.start()
        return self

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                if not self.store.renew_lease(self.lease_id, ttl=self.ttl):
                    self.lost = True
                    return
                self.renewals += 1
            except Exception:  # noqa: BLE001
                # 数据库短暂忙等：下个周期重试，不杀死任务
                continue

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=timeout)

    @property
    def running(self) -> bool:
        return self._thread.is_alive()

