"""主控-分控桥：分控注册 / 心跳 / 设备池聚合 + 分控侧上报客户端（2026-12-23）。

用途：多主机部署时把分控节点（另一台跑着 `phonectl serve` 的机器）的设备池注册到主控，
主控通过 `GET /subcontrols` 看节点在线状态、通过 `GET /subcontrols/devices` 看聚合设备池；
分控侧用 `phonectl subcontrol run` 常驻上报（注册一次 → state file 保存 id/secret → 周期心跳）。

如实限制：
- 只做**注册/心跳/设备池聚合查看**，主控→分控的**动作转发/脚本下发未做**（设备仍由各自控制面执行）；
- 存储为单机 SQLite（`subcontrols.db`），多主控实例共享需共享文件系统/后续迁移 Postgres；
- 心跳本身不带 Bearer token，只校验 `X-Subcontrol-Secret`（secret 只注册响应里返回一次，库中存 sha256）；
- 无 mTLS/消息签名；明文 HTTP 仅限内网/反代 TLS 之后使用；
- 聚合设备 id 不去重（不同分控可能出现同名设备 id，聚合结果带 `control_id` 区分）。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

from phonectl.db import Database, IntegrityError, open_db


class SubControlError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def _hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _normalize_devices(devices: Any) -> list[dict[str, Any]]:
    from phonectl.models import Device

    if devices is None:
        return []
    if not isinstance(devices, list):
        raise SubControlError("bad_devices", "devices 必须是数组")
    out: list[dict[str, Any]] = []
    for i, d in enumerate(devices):
        if not isinstance(d, dict):
            raise SubControlError("bad_devices", f"devices[{i}] 必须是对象")
        try:
            dev = Device(**d)
        except Exception as exc:  # noqa: BLE001
            raise SubControlError("bad_devices", f"devices[{i}] 不合法: {exc}") from exc
        out.append(dev.model_dump())
    return out


class SubControlStore:
    """分控节点登记表（SQLite）。"""

    def __init__(self, path: Any):
        self._owns_db = not isinstance(path, Database)
        if isinstance(path, Database):
            self.db = path
            self.path = Path("postgres")
        else:
            self.path = Path(path)
            self.db = open_db(self.path, dsn=os.environ.get("PHONECTL_SUBCONTROL_DSN") or None)
        self._lock = self.db.lock
        self._conn = self.db.conn
        if self.db.backend == "sqlite":
            self._conn.execute("PRAGMA busy_timeout=5000")
        self.db.init_schema(
            """CREATE TABLE IF NOT EXISTS subcontrols (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                url TEXT NOT NULL,
                token TEXT NOT NULL DEFAULT '',
                secret_hash TEXT NOT NULL,
                devices_json TEXT NOT NULL DEFAULT '[]',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                last_seen REAL
            )"""
        )

    def close(self) -> None:
        if self._owns_db:
            try:
                self.db.close()
            except Exception:  # noqa: BLE001
                pass

    def _row(self, row: Any, now: float, offline_after: float) -> dict[str, Any]:
        last_seen = row["last_seen"]
        online = last_seen is not None and (now - float(last_seen)) <= max(0.0, offline_after)
        status = "online" if online else ("offline" if last_seen is not None else "pending")
        try:
            devices = json.loads(row["devices_json"] or "[]")
        except Exception:  # noqa: BLE001
            devices = []
        return {
            "id": row["id"],
            "name": row["name"],
            "url": row["url"],
            "token_present": bool(row["token"]),
            "devices": devices,
            "device_count": len(devices),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "last_seen": last_seen,
            "online": online,
            "status": status,
        }

    def _validate_url(self, url: str) -> str:
        u = str(url or "").strip()
        if not (u.startswith("http://") or u.startswith("https://")):
            raise SubControlError("bad_url", "url 必须以 http:// 或 https:// 开头")
        return u.rstrip("/")

    def register(self, name: str, url: str, devices: Any = None, token: str = "",
                 subcontrol_id: str | None = None, now: float | None = None) -> dict[str, Any]:
        nm = str(name or "").strip()
        if not nm:
            raise SubControlError("bad_name", "name 不能为空")
        if len(nm) > 80:
            raise SubControlError("bad_name", "name 最长 80 字符")
        u = self._validate_url(url)
        devs = _normalize_devices(devices)
        t = time.time() if now is None else float(now)
        secret = secrets.token_urlsafe(24)
        with self._lock:
            existing = None
            sid = str(subcontrol_id).strip() if subcontrol_id else None
            if sid:
                existing = self._conn.execute("SELECT * FROM subcontrols WHERE id=?", (sid,)).fetchone()
                if existing is None and not sid.startswith("sc-"):
                    pass  # 允许指定任意 id
                if existing is None:
                    # 指定了不存在的 id：允许创建（幂等重注册场景：state 文件丢失后沿用旧 id）
                    pass
            if existing is not None:
                self._conn.execute(
                    "UPDATE subcontrols SET name=?, url=?, token=?, secret_hash=?, devices_json=?, "
                    "updated_at=?, last_seen=NULL WHERE id=?",
                    (nm, u, str(token or ""), _hash_secret(secret),
                     json.dumps(devs, ensure_ascii=False), t, sid),
                )
                self._conn.commit()
            else:
                sid = sid or f"sc-{uuid.uuid4().hex[:10]}"
                try:
                    self._conn.execute(
                        "INSERT INTO subcontrols (id,name,url,token,secret_hash,devices_json,created_at,updated_at,last_seen) "
                        "VALUES (?,?,?,?,?,?,?,?,NULL)",
                        (sid, nm, u, str(token or ""), _hash_secret(secret),
                         json.dumps(devs, ensure_ascii=False), t, t),
                    )
                    self._conn.commit()
                except IntegrityError as exc:
                    self._conn.rollback()
                    raise SubControlError("already_exists", f"分控 id 已存在: {sid}") from exc
            row = self._conn.execute("SELECT * FROM subcontrols WHERE id=?", (sid,)).fetchone()
        out = self._row(row, t, offline_after=0.0)
        out["online"] = False
        out["status"] = "pending"
        out["secret"] = secret  # 仅注册响应返回一次
        out["updated_existing"] = existing is not None
        return out

    def heartbeat(self, subcontrol_id: str, secret: str, devices: Any = None,
                  now: float | None = None) -> dict[str, Any]:
        t = time.time() if now is None else float(now)
        with self._lock:
            row = self._conn.execute("SELECT * FROM subcontrols WHERE id=?", (str(subcontrol_id),)).fetchone()
            if row is None:
                raise SubControlError("not_found", f"未知分控: {subcontrol_id}")
            got = _hash_secret(str(secret or ""))
            if not hmac.compare_digest(got, str(row["secret_hash"])):
                raise SubControlError("unauthorized", "分控 secret 不匹配")
            if devices is not None:
                devs = _normalize_devices(devices)
                self._conn.execute(
                    "UPDATE subcontrols SET devices_json=?, last_seen=?, updated_at=? WHERE id=?",
                    (json.dumps(devs, ensure_ascii=False), t, t, str(subcontrol_id)),
                )
            else:
                self._conn.execute(
                    "UPDATE subcontrols SET last_seen=?, updated_at=? WHERE id=?",
                    (t, t, str(subcontrol_id)),
                )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM subcontrols WHERE id=?", (str(subcontrol_id),)).fetchone()
        out = self._row(row, t, offline_after=1e9)
        out["online"] = True
        out["status"] = "online"
        return out

    def list(self, *, now: float | None = None, offline_after: float = 45.0) -> list[dict[str, Any]]:
        t = time.time() if now is None else float(now)
        with self._lock:
            rows = self._conn.execute("SELECT * FROM subcontrols ORDER BY created_at ASC, id ASC").fetchall()
        return [self._row(r, t, offline_after) for r in rows]

    def get(self, subcontrol_id: str, *, now: float | None = None,
            offline_after: float = 45.0) -> dict[str, Any] | None:
        t = time.time() if now is None else float(now)
        with self._lock:
            row = self._conn.execute("SELECT * FROM subcontrols WHERE id=?", (str(subcontrol_id),)).fetchone()
        return self._row(row, t, offline_after) if row is not None else None

    def delete(self, subcontrol_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM subcontrols WHERE id=?", (str(subcontrol_id),))
            self._conn.commit()
            return cur.rowcount > 0

    def connection_info(self, subcontrol_id: str) -> dict[str, str]:
        """内部用：取分控的 url/token（用于主控→分控动作转发；不对外 HTTP 返回）。"""
        with self._lock:
            row = self._conn.execute("SELECT url, token FROM subcontrols WHERE id=?",
                                     (str(subcontrol_id),)).fetchone()
        if row is None:
            raise SubControlError("not_found", f"未知分控: {subcontrol_id}")
        return {"url": str(row["url"]), "token": str(row["token"] or "")}

    def aggregate_devices(self, local_devices: list[dict[str, Any]] | None = None, *,
                          now: float | None = None, offline_after: float = 45.0) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for d in local_devices or []:
            row = dict(d)
            row.update(control_id="local", control_name="local", control_url="",
                       control_online=True, source="local")
            out.append(row)
        for sc in self.list(now=now, offline_after=offline_after):
            for d in sc["devices"]:
                row = dict(d)
                row.update(control_id=sc["id"], control_name=sc["name"], control_url=sc["url"],
                           control_online=sc["online"], source="subcontrol")
                out.append(row)
        return out


# 主控→分控动作转发的白名单（method, 路径模板）；只转发显式设备动作，不转发任意路径/脚本/流程
ACTION_ROUTES: dict[str, tuple[str, str]] = {
    "observe": ("GET", "/devices/{device}/observe"),
    "screenshot": ("GET", "/devices/{device}/screenshot"),
    "tap": ("POST", "/devices/{device}/tap"),
    "tap_text": ("POST", "/devices/{device}/tap-text"),
    "swipe": ("POST", "/devices/{device}/swipe"),
    "type": ("POST", "/devices/{device}/type"),
    "repair": ("POST", "/devices/{device}/repair"),
}


class SubControlForwardError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(f"{status}: {detail}")
        self.status = status
        self.detail = detail


def forward_device_action(master_url: str, master_token: str, subcontrol_id: str,
                          device_id: str, action: str, params: dict[str, Any] | None = None,
                          timeout_s: float = 30.0) -> dict[str, Any]:
    """分控侧/客户端辅助：经主控 `/subcontrols/{id}/devices/{dev}/action` 调分控设备动作。"""
    payload = {"action": action, "params": params or {}, "timeout_s": float(timeout_s)}
    try:
        return _http_json(
            f"{str(master_url).rstrip('/')}/subcontrols/{subcontrol_id}/devices/{device_id}/action",
            method="POST", payload=payload,
            headers={"X-PhoneCtl-Token": master_token} if master_token else {},
            timeout=max(1.0, float(timeout_s) + 5.0))
    except SubControlClientError as exc:
        msg = str(exc)
        status = 502
        if msg.startswith("HTTP "):
            try:
                status = int(msg.split()[1].rstrip(":"))
            except Exception:  # noqa: BLE001
                pass
        raise SubControlForwardError(status, msg) from exc


# ---------------------------------------------------------------- 分控侧 HTTP 客户端
class SubControlClientError(RuntimeError):
    pass


def _sc_http_forward(url: str, method: str, data: bytes | None,
                     headers: dict[str, str] | None, timeout: float) -> dict[str, Any]:
    """主控转发用：返回 status/bytes/content_type（HTTP 错误也返回内容，由调用方决定映射）。"""
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            return {"status": resp.status, "bytes": resp.read(),
                    "content_type": resp.headers.get("Content-Type", "") if resp.headers else ""}
    except urllib.error.HTTPError as exc:
        return {"status": exc.code, "bytes": exc.read(),
                "content_type": exc.headers.get("Content-Type", "") if exc.headers else ""}


def _http_json(url: str, method: str = "GET", payload: Any = None,
               headers: dict[str, str] | None = None, timeout: float = 5.0) -> Any:
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    hdrs = {"Content-Type": "application/json", "Accept": "application/json"}
    if headers:
        hdrs.update({k: v for k, v in headers.items() if v is not None})
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - 内网/显式配置地址
            raw = resp.read().decode("utf-8", "replace")
            return json.loads(raw) if raw.strip() else None
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8", "replace")[:200]
        except Exception:  # noqa: BLE001
            detail = ""
        raise SubControlClientError(f"HTTP {exc.code}: {detail}") from exc
    except Exception as exc:  # noqa: BLE001
        raise SubControlClientError(str(exc)) from exc


class SubControlAgent:
    """分控侧上报：state file 存 id/secret（重启不重新注册），周期心跳带本机设备池。"""

    def __init__(self, master_url: str, master_token: str, name: str, local_url: str,
                 local_token: str = "", state_file: Any = None, interval: float = 15.0,
                 timeout: float = 5.0):
        self.master_url = str(master_url).rstrip("/")
        self.master_token = str(master_token or "")
        self.name = str(name or "").strip() or "subcontrol"
        self.local_url = str(local_url).rstrip("/")
        self.local_token = str(local_token or "")
        self.state_file = Path(state_file) if state_file else None
        self.interval = max(1.0, float(interval))
        self.timeout = float(timeout)
        self.state: dict[str, Any] = self._load_state()

    def _load_state(self) -> dict[str, Any]:
        if self.state_file and self.state_file.is_file():
            try:
                raw = json.loads(self.state_file.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and raw.get("id") and raw.get("secret"):
                    return raw
            except Exception:  # noqa: BLE001
                pass
        return {}

    def _save_state(self) -> None:
        if not self.state_file:
            return
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self.state_file.write_text(json.dumps(self.state, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            os.chmod(self.state_file, 0o600)
        except OSError:
            pass

    def collect_devices(self) -> list[dict[str, Any]]:
        headers = {"X-PhoneCtl-Token": self.local_token} if self.local_token else {}
        data = _http_json(f"{self.local_url}/devices", headers=headers, timeout=self.timeout)
        if isinstance(data, dict):
            data = data.get("devices") or []
        if not isinstance(data, list):
            raise SubControlClientError("本机 /devices 返回不是数组")
        out: list[dict[str, Any]] = []
        for d in data:
            if not isinstance(d, dict):
                continue
            out.append({
                "id": str(d.get("id") or ""),
                "platform": str(d.get("platform") or "unknown"),
                "name": str(d.get("name") or ""),
                "state": str(d.get("state") or "ready"),
                "meta": d.get("meta") if isinstance(d.get("meta"), dict) else {},
            })
        return out

    def register(self, *, reuse_id: str | None = None) -> dict[str, Any]:
        body: dict[str, Any] = {"name": self.name, "url": self.local_url,
                                "token": self.local_token, "devices": []}
        if reuse_id:
            body["subcontrol_id"] = reuse_id
        headers = {"X-PhoneCtl-Token": self.master_token} if self.master_token else {}
        data = _http_json(f"{self.master_url}/subcontrols", method="POST", payload=body,
                          headers=headers, timeout=self.timeout)
        if not isinstance(data, dict) or not data.get("id") or not data.get("secret"):
            raise SubControlClientError("注册响应缺少 id/secret")
        self.state = {"master_url": self.master_url, "local_url": self.local_url,
                      "id": data["id"], "secret": data["secret"], "name": self.name}
        self._save_state()
        return data

    def ensure(self) -> dict[str, Any]:
        if self.state.get("id") and self.state.get("secret"):
            return self.state
        return self.register()

    def heartbeat_once(self) -> dict[str, Any]:
        st = self.ensure()
        devices = self.collect_devices()
        try:
            resp = _http_json(f"{self.master_url}/subcontrols/{st['id']}/heartbeat", method="POST",
                              payload={"devices": devices}, headers={"X-Subcontrol-Secret": st["secret"]},
                              timeout=self.timeout)
        except SubControlClientError as exc:
            if "HTTP 401" in str(exc) and self.master_token:
                # secret 失效（主控重装/被轮换）→ 用 master token 重新注册拿新 secret
                old_id = st.get("id")
                self.register(reuse_id=old_id)
                resp = _http_json(f"{self.master_url}/subcontrols/{self.state['id']}/heartbeat", method="POST",
                                  payload={"devices": devices},
                                  headers={"X-Subcontrol-Secret": self.state["secret"]}, timeout=self.timeout)
            else:
                raise
        return {"heartbeat": resp, "devices_sent": len(devices), "subcontrol_id": self.state["id"]}

    def run(self, *, once: bool = False) -> dict[str, Any]:
        if once:
            return self.heartbeat_once()
        while True:
            try:
                res = self.heartbeat_once()
                print(f"✔ 心跳 ok id={res['subcontrol_id']} devices={res['devices_sent']}", flush=True)
            except Exception as exc:  # noqa: BLE001
                print(f"⚠ 心跳失败: {exc}", flush=True)
            time.sleep(self.interval)
