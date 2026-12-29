"""控制面多副本共享状态：副本注册、Agent 在线归属、设备归属、Run 归属。

设计（计划 2026-12-23_144813-controlplane-stateless-postgres.md）：
- `MemoryPresence` 用于单机 SQLite / 单元测试（无共享）；
- `PostgresPresence` 用于多副本：表 control_replicas / agent_presence / device_owner / run_ownership；
- TTL：Agent/设备默认 45s（PHONECTL_CLUSTER_TTL），副本心跳默认 10s；超时视为离线；
- `agent_disconnected(agent_id, replica_id)` 只删除归属当前副本的记录，避免旧连接断开误删新副本归属。
如实限制：JSON 字段用 TEXT 存；未做 Postgres 分区/清理调度（由控制面周期调用 cleanup_expired）。
"""
from __future__ import annotations

import json
import threading
import time
from typing import Any

from phonectl.db import Database, open_db

DEFAULT_TTL = 45.0

SCHEMA = """
CREATE TABLE IF NOT EXISTS control_replicas (
  id TEXT PRIMARY KEY,
  url TEXT NOT NULL DEFAULT '',
  devices_json TEXT NOT NULL DEFAULT '[]',
  meta_json TEXT NOT NULL DEFAULT '{}',
  started_at DOUBLE PRECISION NOT NULL,
  last_seen DOUBLE PRECISION NOT NULL
);
CREATE TABLE IF NOT EXISTS agent_presence (
  agent_id TEXT PRIMARY KEY,
  replica_id TEXT NOT NULL,
  devices_json TEXT NOT NULL DEFAULT '[]',
  connected_at DOUBLE PRECISION NOT NULL,
  last_seen DOUBLE PRECISION NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_agent_presence_replica ON agent_presence(replica_id);
CREATE TABLE IF NOT EXISTS device_owner (
  device_id TEXT PRIMARY KEY,
  kind TEXT NOT NULL,
  agent_id TEXT NOT NULL DEFAULT '',
  replica_id TEXT NOT NULL,
  updated_at DOUBLE PRECISION NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_device_owner_replica ON device_owner(replica_id);
CREATE TABLE IF NOT EXISTS run_ownership (
  run_id TEXT PRIMARY KEY,
  replica_id TEXT NOT NULL,
  device_id TEXT NOT NULL DEFAULT '',
  created_at DOUBLE PRECISION NOT NULL,
  expires_at DOUBLE PRECISION NOT NULL
);
"""


def _now(now: float | None) -> float:
    return time.time() if now is None else float(now)


def _jloads(raw: Any, default: Any) -> Any:
    try:
        if raw is None:
            return default
        if isinstance(raw, (list, dict)):
            return raw
        return json.loads(raw)
    except Exception:  # noqa: BLE001
        return default


class MemoryPresence:
    def __init__(self, ttl: float = DEFAULT_TTL):
        self.ttl = float(ttl)
        self._lock = threading.RLock()
        self.replicas: dict[str, dict[str, Any]] = {}
        self.agents: dict[str, dict[str, Any]] = {}
        self.devices: dict[str, dict[str, Any]] = {}
        self.runs: dict[str, dict[str, Any]] = {}

    # ---- replicas ----
    def register_replica(self, replica_id: str, url: str = "", devices: list[dict[str, Any]] | None = None,
                         meta: dict[str, Any] | None = None, now: float | None = None) -> dict[str, Any]:
        t = _now(now)
        with self._lock:
            old = self.replicas.get(replica_id)
            rec = {"id": replica_id, "url": str(url or ""), "devices": list(devices or []),
                   "meta": dict(meta or {}), "started_at": old["started_at"] if old else t, "last_seen": t}
            self.replicas[replica_id] = rec
            return dict(rec)

    def replica_heartbeat(self, replica_id: str, url: str = "", devices: list[dict[str, Any]] | None = None,
                          meta: dict[str, Any] | None = None, now: float | None = None) -> None:
        t = _now(now)
        with self._lock:
            rec = self.replicas.get(replica_id)
            if rec is None:
                self.replicas[replica_id] = {"id": replica_id, "url": str(url or ""),
                                             "devices": list(devices or []), "meta": dict(meta or {}),
                                             "started_at": t, "last_seen": t}
            else:
                if url:
                    rec["url"] = str(url)
                if devices is not None:
                    rec["devices"] = list(devices)
                if meta is not None:
                    rec["meta"] = dict(meta)
                rec["last_seen"] = t

    def list_replicas(self, now: float | None = None, ttl: float | None = None) -> list[dict[str, Any]]:
        t = _now(now)
        ttl = self.ttl if ttl is None else float(ttl)
        with self._lock:
            out = []
            for r in self.replicas.values():
                d = dict(r)
                d["online"] = (t - float(r["last_seen"])) <= ttl
                out.append(d)
            return sorted(out, key=lambda x: x["id"])

    def remove_replica(self, replica_id: str) -> bool:
        with self._lock:
            return self.replicas.pop(replica_id, None) is not None

    # ---- agents / devices ----
    def agent_connected(self, agent_id: str, replica_id: str, devices: list[dict[str, Any]] | None = None,
                        now: float | None = None) -> None:
        t = _now(now)
        devs = [dict(d) for d in (devices or [])]
        with self._lock:
            self.agents[agent_id] = {"agent_id": agent_id, "replica_id": replica_id, "devices": devs,
                                     "connected_at": t, "last_seen": t}
            # 清除该 agent 旧设备归属（可能换副本）
            for did in [k for k, v in self.devices.items() if v["kind"] == "agent" and v["agent_id"] == agent_id]:
                self.devices.pop(did, None)
            for d in devs:
                did = str(d.get("id") or "")
                if did:
                    self.devices[did] = {"device_id": did, "kind": "agent", "agent_id": agent_id,
                                         "replica_id": replica_id, "updated_at": t}

    def agent_disconnected(self, agent_id: str, replica_id: str) -> bool:
        with self._lock:
            cur = self.agents.get(agent_id)
            if cur is None or cur["replica_id"] != replica_id:
                return False
            self.agents.pop(agent_id, None)
            for did in [k for k, v in self.devices.items()
                        if v["kind"] == "agent" and v["agent_id"] == agent_id and v["replica_id"] == replica_id]:
                self.devices.pop(did, None)
            return True

    def touch_agents(self, replica_id: str, now: float | None = None) -> int:
        t = _now(now)
        n = 0
        with self._lock:
            for a in self.agents.values():
                if a["replica_id"] == replica_id:
                    a["last_seen"] = t
                    n += 1
            for d in self.devices.values():
                if d["replica_id"] == replica_id and d["kind"] == "agent":
                    d["updated_at"] = t
        return n

    def agent_owner(self, agent_id: str, now: float | None = None, ttl: float | None = None) -> dict[str, Any] | None:
        t = _now(now)
        ttl = self.ttl if ttl is None else float(ttl)
        with self._lock:
            a = self.agents.get(agent_id)
            if a is None:
                return None
            d = dict(a)
            d["online"] = (t - float(a["last_seen"])) <= ttl
            return d

    def device_owner(self, device_id: str, now: float | None = None, ttl: float | None = None) -> dict[str, Any] | None:
        t = _now(now)
        ttl = self.ttl if ttl is None else float(ttl)
        with self._lock:
            d = self.devices.get(device_id)
            if d is None:
                return None
            out = dict(d)
            out["online"] = (t - float(d["updated_at"])) <= ttl
            return out

    def register_local_devices(self, replica_id: str, devices: list[dict[str, Any]],
                               now: float | None = None) -> int:
        t = _now(now)
        ids = {str(d.get("id")) for d in devices if isinstance(d, dict) and d.get("id")}
        with self._lock:
            # 清理该副本已消失的本地设备
            for did in [k for k, v in self.devices.items()
                        if v["kind"] == "local" and v["replica_id"] == replica_id and k not in ids]:
                self.devices.pop(did, None)
            for did in ids:
                self.devices[did] = {"device_id": did, "kind": "local", "agent_id": "",
                                     "replica_id": replica_id, "updated_at": t}
        return len(ids)

    def list_agents(self, now: float | None = None, ttl: float | None = None) -> list[dict[str, Any]]:
        t = _now(now)
        ttl = self.ttl if ttl is None else float(ttl)
        with self._lock:
            out = []
            for a in self.agents.values():
                d = dict(a)
                d["online"] = (t - float(a["last_seen"])) <= ttl
                out.append(d)
            return sorted(out, key=lambda x: x["agent_id"])

    def online_agents_for_replica(self, replica_id: str, now: float | None = None,
                                  ttl: float | None = None) -> set[str]:
        t = _now(now)
        ttl = self.ttl if ttl is None else float(ttl)
        with self._lock:
            return {a["agent_id"] for a in self.agents.values()
                    if a["replica_id"] == replica_id and (t - float(a["last_seen"])) <= ttl}

    # ---- runs ----
    def register_run(self, run_id: str, replica_id: str, device_id: str = "", ttl: float = 3600.0,
                     now: float | None = None) -> None:
        t = _now(now)
        with self._lock:
            self.runs[run_id] = {"run_id": run_id, "replica_id": replica_id, "device_id": device_id,
                                 "created_at": t, "expires_at": t + float(ttl)}

    def run_owner(self, run_id: str, now: float | None = None) -> dict[str, Any] | None:
        t = _now(now)
        with self._lock:
            r = self.runs.get(run_id)
            if r is None:
                return None
            d = dict(r)
            d["online"] = t <= float(r["expires_at"])
            return d

    def cleanup_expired(self, now: float | None = None, ttl: float | None = None) -> dict[str, int]:
        t = _now(now)
        ttl = self.ttl if ttl is None else float(ttl)
        with self._lock:
            expired_agents = [k for k, a in self.agents.items() if (t - float(a["last_seen"])) > ttl]
            for aid in expired_agents:
                self.agents.pop(aid, None)
            expired_devs = [k for k, d in self.devices.items() if (t - float(d["updated_at"])) > ttl]
            for did in expired_devs:
                self.devices.pop(did, None)
            expired_runs = [k for k, r in self.runs.items() if t > float(r["expires_at"])]
            for rid in expired_runs:
                self.runs.pop(rid, None)
        return {"agents": len(expired_agents), "devices": len(expired_devs), "runs": len(expired_runs)}

    def status(self, now: float | None = None, ttl: float | None = None) -> dict[str, Any]:
        reps = self.list_replicas(now=now, ttl=ttl)
        ags = self.list_agents(now=now, ttl=ttl)
        with self._lock:
            devs = list(self.devices.values())
        return {"replicas": reps, "agents": ags, "online_agents": len([a for a in ags if a["online"]]),
                "device_owners": len(devs)}


class PostgresPresence:
    def __init__(self, db: Database, ttl: float = DEFAULT_TTL):
        if db.backend != "postgres":
            raise ValueError("PostgresPresence 需要 postgres 后端 Database")
        self.db = db
        self.ttl = float(ttl)
        self.db.init_schema(SCHEMA)

    def register_replica(self, replica_id: str, url: str = "", devices: list[dict[str, Any]] | None = None,
                         meta: dict[str, Any] | None = None, now: float | None = None) -> dict[str, Any]:
        t = _now(now)
        with self.db.transaction() as c:
            c.execute(
                "INSERT INTO control_replicas (id, url, devices_json, meta_json, started_at, last_seen) "
                "VALUES (?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET url=excluded.url, "
                "devices_json=excluded.devices_json, meta_json=excluded.meta_json, last_seen=excluded.last_seen",
                (replica_id, str(url or ""), json.dumps(list(devices or []), ensure_ascii=False),
                 json.dumps(dict(meta or {}), ensure_ascii=False), t, t))
            row = c.execute("SELECT * FROM control_replicas WHERE id=?", (replica_id,)).fetchone()
        return {"id": row["id"], "url": row["url"], "devices": _jloads(row["devices_json"], []),
                "meta": _jloads(row["meta_json"], {}), "started_at": row["started_at"],
                "last_seen": row["last_seen"]}

    def replica_heartbeat(self, replica_id: str, url: str = "", devices: list[dict[str, Any]] | None = None,
                          meta: dict[str, Any] | None = None, now: float | None = None) -> None:
        t = _now(now)
        with self.db.transaction() as c:
            row = c.execute("SELECT * FROM control_replicas WHERE id=?", (replica_id,)).fetchone()
            if row is None:
                c.execute("INSERT INTO control_replicas (id, url, devices_json, meta_json, started_at, last_seen) "
                          "VALUES (?,?,?,?,?,?)",
                          (replica_id, str(url or ""), json.dumps(list(devices or [])),
                           json.dumps(dict(meta or {})), t, t))
                return
            new_url = str(url) if url else row["url"]
            new_dev = json.dumps(list(devices), ensure_ascii=False) if devices is not None else row["devices_json"]
            new_meta = json.dumps(dict(meta), ensure_ascii=False) if meta is not None else row["meta_json"]
            c.execute("UPDATE control_replicas SET url=?, devices_json=?, meta_json=?, last_seen=? WHERE id=?",
                      (new_url, new_dev, new_meta, t, replica_id))

    def list_replicas(self, now: float | None = None, ttl: float | None = None) -> list[dict[str, Any]]:
        t = _now(now)
        ttl = self.ttl if ttl is None else float(ttl)
        rows = self.db.query("SELECT * FROM control_replicas ORDER BY id")
        out = []
        for r in rows:
            out.append({"id": r["id"], "url": r["url"], "devices": _jloads(r["devices_json"], []),
                        "meta": _jloads(r["meta_json"], {}), "started_at": r["started_at"],
                        "last_seen": r["last_seen"],
                        "online": (t - float(r["last_seen"])) <= ttl})
        return out

    def remove_replica(self, replica_id: str) -> bool:
        return self.db.execute("DELETE FROM control_replicas WHERE id=?", (replica_id,)) > 0

    # ---- agents / devices ----
    def agent_connected(self, agent_id: str, replica_id: str, devices: list[dict[str, Any]] | None = None,
                        now: float | None = None) -> None:
        t = _now(now)
        devs = [dict(d) for d in (devices or [])]
        dj = json.dumps(devs, ensure_ascii=False)
        with self.db.transaction() as c:
            c.execute(
                "INSERT INTO agent_presence (agent_id, replica_id, devices_json, connected_at, last_seen) "
                "VALUES (?,?,?,?,?) ON CONFLICT(agent_id) DO UPDATE SET replica_id=excluded.replica_id, "
                "devices_json=excluded.devices_json, last_seen=excluded.last_seen",
                (agent_id, replica_id, dj, t, t))
            c.execute("DELETE FROM device_owner WHERE kind='agent' AND agent_id=?", (agent_id,))
            for d in devs:
                did = str(d.get("id") or "")
                if did:
                    c.execute(
                        "INSERT INTO device_owner (device_id, kind, agent_id, replica_id, updated_at) "
                        "VALUES (?,?,?,?,?) ON CONFLICT(device_id) DO UPDATE SET kind=excluded.kind, "
                        "agent_id=excluded.agent_id, replica_id=excluded.replica_id, updated_at=excluded.updated_at",
                        (did, "agent", agent_id, replica_id, t))

    def agent_disconnected(self, agent_id: str, replica_id: str) -> bool:
        with self.db.transaction() as c:
            row = c.execute("SELECT replica_id FROM agent_presence WHERE agent_id=?", (agent_id,)).fetchone()
            if row is None or row["replica_id"] != replica_id:
                return False
            c.execute("DELETE FROM agent_presence WHERE agent_id=? AND replica_id=?", (agent_id, replica_id))
            c.execute("DELETE FROM device_owner WHERE kind='agent' AND agent_id=? AND replica_id=?",
                      (agent_id, replica_id))
            return True

    def touch_agents(self, replica_id: str, now: float | None = None) -> int:
        t = _now(now)
        with self.db.transaction() as c:
            cur = c.execute("UPDATE agent_presence SET last_seen=? WHERE replica_id=?", (t, replica_id))
            n = int(cur.rowcount)
            c.execute("UPDATE device_owner SET updated_at=? WHERE replica_id=? AND kind='agent'", (t, replica_id))
        return n

    def agent_owner(self, agent_id: str, now: float | None = None, ttl: float | None = None) -> dict[str, Any] | None:
        t = _now(now)
        ttl = self.ttl if ttl is None else float(ttl)
        row = self.db.query_one("SELECT * FROM agent_presence WHERE agent_id=?", (agent_id,))
        if row is None:
            return None
        return {"agent_id": row["agent_id"], "replica_id": row["replica_id"],
                "devices": _jloads(row["devices_json"], []), "connected_at": row["connected_at"],
                "last_seen": row["last_seen"], "online": (t - float(row["last_seen"])) <= ttl}

    def device_owner(self, device_id: str, now: float | None = None, ttl: float | None = None) -> dict[str, Any] | None:
        t = _now(now)
        ttl = self.ttl if ttl is None else float(ttl)
        row = self.db.query_one("SELECT * FROM device_owner WHERE device_id=?", (device_id,))
        if row is None:
            return None
        return {"device_id": row["device_id"], "kind": row["kind"], "agent_id": row["agent_id"],
                "replica_id": row["replica_id"], "updated_at": row["updated_at"],
                "online": (t - float(row["updated_at"])) <= ttl}

    def register_local_devices(self, replica_id: str, devices: list[dict[str, Any]],
                               now: float | None = None) -> int:
        t = _now(now)
        ids = [str(d.get("id")) for d in devices if isinstance(d, dict) and d.get("id")]
        with self.db.transaction() as c:
            rows = c.execute("SELECT device_id FROM device_owner WHERE kind='local' AND replica_id=?",
                             (replica_id,)).fetchall()
            existing = {r["device_id"] for r in rows}
            for did in existing - set(ids):
                c.execute("DELETE FROM device_owner WHERE device_id=? AND kind='local' AND replica_id=?",
                          (did, replica_id))
            for did in ids:
                c.execute(
                    "INSERT INTO device_owner (device_id, kind, agent_id, replica_id, updated_at) "
                    "VALUES (?,?,?,?,?) ON CONFLICT(device_id) DO UPDATE SET kind=excluded.kind, "
                    "agent_id=excluded.agent_id, replica_id=excluded.replica_id, updated_at=excluded.updated_at",
                    (did, "local", "", replica_id, t))
        return len(ids)

    def list_agents(self, now: float | None = None, ttl: float | None = None) -> list[dict[str, Any]]:
        t = _now(now)
        ttl = self.ttl if ttl is None else float(ttl)
        rows = self.db.query("SELECT * FROM agent_presence ORDER BY agent_id")
        out = []
        for r in rows:
            out.append({"agent_id": r["agent_id"], "replica_id": r["replica_id"],
                        "devices": _jloads(r["devices_json"], []), "connected_at": r["connected_at"],
                        "last_seen": r["last_seen"],
                        "online": (t - float(r["last_seen"])) <= ttl})
        return out

    def online_agents_for_replica(self, replica_id: str, now: float | None = None,
                                  ttl: float | None = None) -> set[str]:
        t = _now(now)
        ttl = self.ttl if ttl is None else float(ttl)
        rows = self.db.query("SELECT agent_id FROM agent_presence WHERE replica_id=?", (replica_id,))
        out = set()
        for r in rows:
            a = self.agent_owner(r["agent_id"], now=t, ttl=ttl)
            if a and a["online"]:
                out.add(a["agent_id"])
        return out

    # ---- runs ----
    def register_run(self, run_id: str, replica_id: str, device_id: str = "", ttl: float = 3600.0,
                     now: float | None = None) -> None:
        t = _now(now)
        self.db.execute(
            "INSERT INTO run_ownership (run_id, replica_id, device_id, created_at, expires_at) "
            "VALUES (?,?,?,?,?) ON CONFLICT(run_id) DO UPDATE SET replica_id=excluded.replica_id, "
            "device_id=excluded.device_id, expires_at=excluded.expires_at",
            (run_id, replica_id, device_id, t, t + float(ttl)))

    def run_owner(self, run_id: str, now: float | None = None) -> dict[str, Any] | None:
        t = _now(now)
        row = self.db.query_one("SELECT * FROM run_ownership WHERE run_id=?", (run_id,))
        if row is None:
            return None
        return {"run_id": row["run_id"], "replica_id": row["replica_id"], "device_id": row["device_id"],
                "created_at": row["created_at"], "expires_at": row["expires_at"],
                "online": t <= float(row["expires_at"])}

    def cleanup_expired(self, now: float | None = None, ttl: float | None = None) -> dict[str, int]:
        t = _now(now)
        ttl = self.ttl if ttl is None else float(ttl)
        cutoff = t - ttl
        with self.db.transaction() as c:
            exp_agents = [r["agent_id"] for r in c.execute(
                "SELECT agent_id FROM agent_presence WHERE last_seen < ?", (cutoff,)).fetchall()]
            for aid in exp_agents:
                c.execute("DELETE FROM agent_presence WHERE agent_id=?", (aid,))
                c.execute("DELETE FROM device_owner WHERE kind='agent' AND agent_id=?", (aid,))
            cur_d = c.execute("DELETE FROM device_owner WHERE updated_at < ?", (cutoff,))
            cur_r = c.execute("DELETE FROM run_ownership WHERE expires_at < ?", (t,))
            n_dev = int(cur_d.rowcount) + len(exp_agents)  # 含随 agent 删除的设备
            n_run = int(cur_r.rowcount)
        return {"agents": len(exp_agents), "devices": n_dev, "runs": n_run}

    def status(self, now: float | None = None, ttl: float | None = None) -> dict[str, Any]:
        reps = self.list_replicas(now=now, ttl=ttl)
        ags = self.list_agents(now=now, ttl=ttl)
        devs = self.db.query_one("SELECT COUNT(*) AS n FROM device_owner")
        return {"replicas": reps, "agents": ags, "online_agents": len([a for a in ags if a["online"]]),
                "device_owners": int(devs["n"]) if devs else 0}


def open_presence(sqlite_path: str | Any = ":memory:", *, dsn: str | None = None,
                  backend: str | None = None, ttl: float = DEFAULT_TTL):
    """按 env/参数选 Memory（sqlite）或 PostgresPresence。"""
    b, target = __import__("phonectl.db", fromlist=["resolve_backend"]).resolve_backend(sqlite_path, dsn=dsn, backend=backend)
    if b == "sqlite":
        return MemoryPresence(ttl=ttl)
    return PostgresPresence(open_db(sqlite_path, dsn=target, backend="postgres"), ttl=ttl)
