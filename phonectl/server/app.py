"""HTTP/SSE 控制面（FastAPI）。"""
from __future__ import annotations

import asyncio
import hashlib
import json
from contextlib import asynccontextmanager
import os
import re
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field, model_validator
from sse_starlette.sse import EventSourceResponse

from phonectl import __version__
from phonectl.agent_protocol import ErrorCode, ErrorInfo, Hello, ProtocolError, parse_message
from phonectl.agents.registry import (
    AgentCallError,
    AgentError,
    AgentOfflineError,
    AgentRegistry,
    AgentTimeoutError,
)
from phonectl.evidence.diff import diff_paths, render_diff_markdown
from phonectl.devices.drivers.base import DriverError
from phonectl.flows.schema import FlowError, parse_flow
from phonectl.remote.registry import RemoteRegistry
from phonectl.server.openapi import API_DESCRIPTION, OPENAPI_TAGS, decorate_openapi
from phonectl.server.security import token_ok
from phonectl.service import AppState

WEB_DIR = Path(__file__).resolve().parents[2] / "web"


class TapIn(BaseModel):
    x: float
    y: float
    norm: bool = True
    label: str | None = None


class TapTextIn(BaseModel):
    target: str
    by: str = "auto"


class RecordStopIn(BaseModel):
    name: str | None = None


class FlowValidateIn(BaseModel):
    flow: dict[str, Any]


class FlowSaveIn(BaseModel):
    name: str
    flow: dict[str, Any]
    flows: str | None = None


class SwipeIn(BaseModel):
    x1: float
    y1: float
    x2: float
    y2: float
    duration_ms: int = 300
    norm: bool = True


class TypeIn(BaseModel):
    text: str = Field(min_length=1)
    submit: bool = False


class PressIn(BaseModel):
    button: str = Field(pattern="^(home|back)$")


class ClientLlmIn(BaseModel):
    """客户端「AI 设置」：api_key 留空 = 保留原值；base_url/model 缺省用默认/旧值。"""
    api_key: str = ""
    base_url: str = ""
    model: str = ""


class ClientUpdateApplyIn(BaseModel):
    """客户端安装更新：path 留空 = 用数据目录 updates/ 里最新下载的包（只能装该目录下的文件）。"""
    path: str = ""


class RunIn(BaseModel):
    device_id: str | None = None
    vars: dict[str, str] = Field(default_factory=dict)
    flows: str | None = None


class DiffIn(BaseModel):
    a: str
    b: str


class GroupRunIn(BaseModel):
    device_ids: list[str] = Field(default_factory=list)
    flow: str
    vars: dict[str, str] = Field(default_factory=dict)
    flows: str | None = None
    jitter_ms: int = Field(default=800, ge=0, le=10000)
    max_workers: int = Field(default=4, ge=1, le=16)


class RemoteCallIn(BaseModel):
    method: str
    params: dict[str, Any] = Field(default_factory=dict)
    timeout: float = Field(default=30.0, ge=1, le=300)


class QueueTaskIn(BaseModel):
    method: str = Field(min_length=1)
    agent_id: str | None = None
    device_id: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    timeout_s: float = Field(default=30.0, ge=0.5, le=600)
    max_attempts: int = Field(default=3, ge=1, le=10)
    delay_s: float = Field(default=0.0, ge=0.0, le=86400.0)


class SubControlRegisterIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    url: str = Field(min_length=1)
    token: str = ""
    devices: list[dict[str, Any]] = Field(default_factory=list)
    subcontrol_id: str | None = None


class SubControlHeartbeatIn(BaseModel):
    devices: list[dict[str, Any]] | None = None


class SubControlActionIn(BaseModel):
    action: str = Field(min_length=1)
    params: dict[str, Any] = Field(default_factory=dict)
    timeout_s: float = Field(default=30.0, ge=0.5, le=300)


class SubControlBatchIn(SubControlActionIn):
    device_ids: list[str] = Field(min_length=1, max_length=64)
    jitter_ms: int = Field(default=0, ge=0, le=10000)
    max_workers: int = Field(default=4, ge=1, le=16)


class SubControlFlowIn(BaseModel):
    name: str | None = None
    flow: dict[str, Any]


class SubControlFlowRunIn(BaseModel):
    device_ids: list[str] = Field(min_length=1, max_length=64)
    vars: dict[str, str] = Field(default_factory=dict)
    jitter_ms: int = Field(default=800, ge=0, le=10000)
    max_workers: int = Field(default=4, ge=1, le=16)
    timeout_s: float = Field(default=40.0, ge=0.5, le=600)


class AgentScriptRunIn(BaseModel):
    script_id: str | None = None
    source: str | None = None
    params: dict[str, Any] | str | None = None
    timeout_ms: int = Field(default=0, ge=0, le=3_600_000)
    wait_s: float = Field(default=10.0, ge=0, le=120)
    encrypt: bool = False


class GroupActionIn(BaseModel):
    device_ids: list[str]
    action: str
    params: dict[str, Any] = Field(default_factory=dict)
    jitter_ms: int = Field(default=300, ge=0, le=10000)
    max_workers: int = Field(default=4, ge=1, le=16)


class GroupScriptRunIn(BaseModel):
    device_ids: list[str] = Field(default_factory=list)
    source: str | None = None
    script_id: str | None = None
    params: dict[str, Any] | str | None = None
    timeout_ms: int = Field(default=0, ge=0, le=3_600_000)
    wait_s: float = Field(default=10.0, ge=0, le=120)
    encrypt: bool = False
    jitter_ms: int = Field(default=0, ge=0, le=10000)
    max_workers: int = Field(default=4, ge=1, le=16)


class GroupScriptStopIn(BaseModel):
    device_ids: list[str] = Field(default_factory=list)
    script_id: str


class AliasIn(BaseModel):
    alias: str = Field(default="", max_length=80)


class GroupSaveIn(BaseModel):
    device_ids: list[str] = Field(default_factory=list)
    append: bool = False


class ChatIn(BaseModel):
    goal: str | None = None
    device_id: str | None = None
    max_steps: int = Field(default=12, ge=1, le=30)
    devices: Any = None  # 设备选择器：{mode:'all'|'group'|'ids'|'single', ...} 或 "all"/"group:名"/"id1,id2"
    dry_run: bool = False
    max_devices: int = Field(default=8, ge=1, le=32)
    max_tokens: int = Field(default=0, ge=0, le=2_000_000)
    template: str | None = None

    @model_validator(mode="after")
    def _goal_or_template(self) -> "ChatIn":
        if self.template is None and not (self.goal or "").strip():
            raise ValueError("goal 不能为空（或提供 template）")
        return self


class UiTemplateIn(BaseModel):
    id: str | None = None
    name: str = Field(min_length=1, max_length=120)
    html: str = ""
    css: str = ""
    js: str = ""
    width: int = Field(default=720, ge=120, le=1400)
    height: int = Field(default=480, ge=80, le=1400)


class ScheduleIn(BaseModel):
    name: str
    kind: str = "flow"
    flow: str | None = None
    flows: str | None = None
    device_id: str | None = None
    cron: str | None = None
    interval: float | None = None
    variables: dict[str, str] = Field(default_factory=dict)
    goal: str = ""
    template: str | None = None
    devices: Any = None
    dry_run: bool = False
    max_steps: int = 8
    max_tokens: int = 0
    max_devices: int = 8


async def iter_events(handle: Any) -> Any:
    """SSE 事件流：按序吐出 handle.events，run 结束后退出。"""
    sent = 0
    while True:
        while sent < len(handle.events):
            ev = handle.events[sent]
            sent += 1
            yield ev
        if handle.done.is_set() and sent >= len(handle.events):
            break
        await asyncio.sleep(0.05)


def _cluster_heartbeat_once(state: Any, presence: Any, replica_id: str, replica_url: str,
                            route_store: Any = None) -> None:
    try:
        state.refresh_devices()
        all_devs = state.pool.list_devices()
        # AgentDriver 的远端设备归属由 Agent WS hello 写入，不能当成本副本本地设备
        agent_ids: set[str] = set()
        for drv in getattr(state.pool, "drivers", []) or []:
            if type(drv).__name__ == "AgentDriver":
                try:
                    agent_ids |= {str(d.id) for d in drv.list_devices()}
                except Exception:  # noqa: BLE001
                    pass
        local_devs = [d.model_dump() for d in all_devs if d.id not in agent_ids]
    except Exception:  # noqa: BLE001
        local_devs = []
    presence.replica_heartbeat(replica_id, replica_url, local_devs)
    presence.register_local_devices(replica_id, local_devs)
    presence.touch_agents(replica_id)
    if route_store is not None and replica_url:
        for d in local_devs:
            try:
                route_store.learn(f"device:{d.get('id')}", replica_url)
            except Exception:  # noqa: BLE001
                pass


async def _cluster_loop(app: FastAPI) -> None:
    state = app.state.phonectl
    presence = app.state.presence
    replica_id = app.state.replica_id
    replica_url = app.state.replica_url
    try:
        interval = max(1.0, float(os.environ.get("PHONECTL_REPLICA_HEARTBEAT", "10")))
    except ValueError:
        interval = 10.0
    ticks = 0
    while True:
        try:
            await asyncio.to_thread(_cluster_heartbeat_once, state, presence, replica_id, replica_url,
                                    getattr(app.state, "route_store", None))
            ticks += 1
            if ticks % 3 == 0:
                await asyncio.to_thread(presence.cleanup_expired)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            pass
        await asyncio.sleep(interval)


@asynccontextmanager
async def _app_lifespan(app: FastAPI):  # type: ignore[no-untyped-def]
    """控制面生命周期：队列 worker + 集群 presence 心跳（postgres 后端启用）。"""
    worker = getattr(app.state, "queue_worker", None)
    if worker is not None:
        worker.start()
    presence = getattr(app.state, "presence", None)
    cluster_task = None
    if presence is not None:
        try:
            await asyncio.to_thread(_cluster_heartbeat_once, app.state.phonectl, presence,
                                    app.state.replica_id, app.state.replica_url,
                                    getattr(app.state, "route_store", None))
        except Exception:  # noqa: BLE001
            pass
        cluster_task = asyncio.create_task(_cluster_loop(app))
    try:
        yield
    finally:
        if cluster_task is not None:
            cluster_task.cancel()
            try:
                await cluster_task
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001
                pass
        if presence is not None:
            try:
                await asyncio.to_thread(presence.register_local_devices, app.state.replica_id, [])
                await asyncio.to_thread(presence.remove_replica, app.state.replica_id)
            except Exception:  # noqa: BLE001
                pass
        pdb = getattr(app.state, "presence_db", None)
        if pdb is not None:
            try:
                pdb.close()
            except Exception:  # noqa: BLE001
                pass
        if worker is not None:
            await worker.stop()


def create_app(state: AppState, token: str = "", llm: Any = None, tenant_store: Any = None,
               audit_store: Any = None) -> FastAPI:
    if tenant_store is None:
        tdb = os.environ.get("PHONECTL_TENANT_DB") or os.environ.get("PHONECTL_CLOUD_DB")
        if tdb:
            from services.cloud.tenant_store import TenantStore

            tenant_store = TenantStore(tdb)
    if audit_store is None:
        from services.audit.store import audit_from_env

        audit_store = audit_from_env("control")
    app = FastAPI(title="phone-ctl", version=__version__, description=API_DESCRIPTION,
                  openapi_tags=OPENAPI_TAGS, lifespan=_app_lifespan)
    _base_openapi = app.openapi

    def _openapi():  # type: ignore[no-untyped-def]
        return decorate_openapi(_base_openapi())

    app.openapi = _openapi  # type: ignore[method-assign]
    app.state.phonectl = state
    app.state.llm = llm
    app.state.tenant_store = tenant_store
    app.state.audit_store = audit_store
    from phonectl.metrics import install_metrics

    def _cluster_metrics() -> dict[str, float]:
        pres = getattr(app.state, "presence", None)
        if pres is None:
            return {"phonectl_cluster_enabled": 0.0}
        try:
            st = pres.status()
        except Exception:  # noqa: BLE001
            return {"phonectl_cluster_enabled": 1.0}
        def _n(v: Any) -> int:
            if isinstance(v, list):
                return len(v)
            if isinstance(v, dict):
                return len(v)
            return int(v or 0)
        return {
            "phonectl_cluster_enabled": 1.0,
            "phonectl_cluster_replicas": float(_n(st.get("replicas"))),
            "phonectl_cluster_agents_online": float(_n(st.get("online_agents"))),
            "phonectl_cluster_device_owners": float(_n(st.get("device_owners"))),
        }

    install_metrics(app, "control", __version__, gauge_provider=_cluster_metrics)

    # ---- 审计中间件：只记录写操作（GET/HEAD/OPTIONS 跳过），不记录 token/api_key ----
    @app.middleware("http")
    async def _audit_mw(request: Request, call_next: Any) -> Any:
        response = await call_next(request)
        if audit_store is not None and request.method not in ("GET", "HEAD", "OPTIONS"):
            path = request.url.path
            if path != "/" and not path.startswith(("/web", "/designer")):
                p = getattr(request.state, "principal", None)
                detail: dict[str, Any] = {"status_code": response.status_code}
                if p:
                    if p.get("kind") == "tenant":
                        actor_type = "tenant"
                        actor_id = str((p.get("tenant") or {}).get("id") or "")
                        detail["key_id"] = str(p.get("key_id") or "")
                        detail["role"] = str(p.get("role") or "")
                    else:
                        actor_type, actor_id = "master", "master"
                else:
                    actor_type, actor_id = "anonymous", ""
                try:
                    audit_store.record(service="control", actor_type=actor_type, actor_id=actor_id,
                                       action=f"http.{request.method.lower()}", target_type="path",
                                       target_id=path, result=str(response.status_code), detail=detail)
                except Exception:  # noqa: BLE001
                    pass
        return response

    registry = RemoteRegistry()
    app.state.remote = registry
    agent_registry = AgentRegistry()
    app.state.agents = agent_registry

    # ---- 多副本集群共享状态（仅 PHONECTL_DB_BACKEND=postgres 启用；SQLite 单机保持原样）----
    import socket as _socket

    presence: Any = None
    presence_db: Any = None
    run_bus: Any = None
    route_store: Any = None
    record_store: Any = None
    config_store: Any = None
    replica_id: str | None = None
    replica_url = ""
    if os.environ.get("PHONECTL_DB_BACKEND", "").strip().lower() == "postgres":
        from phonectl.cluster.presence import PostgresPresence
        from phonectl.db import open_db as _open_db

        try:
            _ttl = float(os.environ.get("PHONECTL_CLUSTER_TTL", "45"))
        except ValueError:
            _ttl = 45.0
        presence_db = _open_db(str(state.cfg.data_root / "presence.db"))
        presence = PostgresPresence(presence_db, ttl=_ttl)
        from phonectl.flows.shared_recorder import SharedRecorderStore

        record_store = SharedRecorderStore(presence_db)
        app.state.record_store = record_store
        from phonectl.config_store import ConfigStore

        config_store = ConfigStore(presence_db)
        app.state.config_store = config_store
        state.config_store = config_store
        from phonectl.cluster.events import PostgresEventBus

        try:
            _bus_poll = float(os.environ.get("PHONECTL_EVENT_POLL_MS", "100")) / 1000.0
        except ValueError:
            _bus_poll = 0.1
        run_bus = PostgresEventBus(presence_db, poll_interval=_bus_poll)
        state.run_bus = run_bus
        app.state.run_bus = run_bus
        # 控制面把本地设备/run 路由写入 Redis（网关多实例共享；失败不影响主流程）
        _redis_url = (os.environ.get("PHONECTL_GATEWAY_REDIS_URL")
                      or os.environ.get("PHONECTL_REDIS_URL") or "").strip()
        if _redis_url:
            try:
                from phonectl.coord import RedisClient as _RedisClient
                from phonectl.gateway import RedisRouteStore as _RedisRouteStore

                try:
                    _rttl = float(os.environ.get("PHONECTL_GATEWAY_ROUTE_TTL", "60"))
                except ValueError:
                    _rttl = 60.0
                route_store = _RedisRouteStore(_RedisClient.from_url(_redis_url, timeout=2.0), ttl=_rttl)
            except Exception:  # noqa: BLE001
                route_store = None
        replica_id = os.environ.get("PHONECTL_REPLICA_ID") or f"{_socket.gethostname()}-{os.getpid()}"
        replica_url = (os.environ.get("PHONECTL_REPLICA_URL")
                       or f"http://{state.cfg.host}:{state.cfg.http_port}")
    state.replica_id = replica_id
    state.presence = presence
    state.replica_url = replica_url
    state.route_store = route_store
    state.config_store = config_store
    if run_bus is None:
        state.run_bus = None
    app.state.presence = presence
    app.state.route_store = route_store
    app.state.presence_db = presence_db
    app.state.replica_id = replica_id
    app.state.replica_url = replica_url

    def _presence_devices(raw: Any) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for d in raw or []:
            if isinstance(d, dict) and d.get("id"):
                out.append({"id": str(d["id"]), "platform": str(d.get("platform") or "")})
            elif isinstance(d, str) and d:
                out.append({"id": d, "platform": ""})
        return out

    if presence is not None:
        import re as _re_cluster

        @app.middleware("http")
        async def _cluster_owner_guard(request: Request, call_next: Any) -> Any:
            async def _replica_url(rid: str) -> str:
                try:
                    for rep in await asyncio.to_thread(presence.list_replicas) or []:
                        if rep.get("id") == rid:
                            return str(rep.get("url") or "")
                except Exception:  # noqa: BLE001
                    pass
                return ""

            m = _re_cluster.match(r"^/devices/([^/]+)(?:/|$)", request.url.path)
            if m:
                dev = m.group(1)
                try:
                    owner = await asyncio.to_thread(presence.device_owner, dev)
                except Exception:  # noqa: BLE001
                    owner = None
                if owner and owner.get("replica_id") and owner["replica_id"] != replica_id:
                    return JSONResponse(status_code=409, content={"detail": {
                        "code": "device_owned_by_other_replica", "device_id": dev,
                        "owner_replica": owner["replica_id"],
                        "owner_url": await _replica_url(owner["replica_id"])}})
            ma = _re_cluster.match(r"^/agents/([^/]+)(?:/|$)", request.url.path)
            if ma:
                aid = ma.group(1)
                try:
                    aowner = await asyncio.to_thread(presence.agent_owner, aid)
                except Exception:  # noqa: BLE001
                    aowner = None
                if aowner and aowner.get("replica_id") and aowner["replica_id"] != replica_id:
                    return JSONResponse(status_code=409, content={"detail": {
                        "code": "agent_owned_by_other_replica", "agent_id": aid,
                        "owner_replica": aowner["replica_id"],
                        "owner_url": await _replica_url(aowner["replica_id"])}})
            return await call_next(request)

    # ---- 持久任务队列（断点续跑）+ sticky 设备绑定 ----
    from phonectl.agents.queue import STATUSES as QUEUE_STATUSES
    from phonectl.agents.queue import QueueError, QueueWorker, TaskQueue

    queue_path = Path(os.environ.get("PHONECTL_AGENT_QUEUE_DB")
                      or str(state.cfg.data_root / "agent_queue.db"))
    task_queue = TaskQueue(queue_path)
    interrupted = task_queue.recover_running()
    if interrupted:
        app.state.queue_recovered = interrupted
    app.state.task_queue = task_queue
    queue_worker = QueueWorker(task_queue, agent_registry,
                               interval=float(os.environ.get("PHONECTL_AGENT_QUEUE_INTERVAL", "0.5")))
    app.state.queue_worker = queue_worker

    def _require_master(request: Request) -> None:
        p = getattr(request.state, "principal", None)
        if p and p.get("kind") == "tenant":
            raise HTTPException(status_code=403, detail="master_only")

    def _register_queue_routes() -> None:
        @app.post("/queue/tasks", dependencies=[Depends(auth)])
        async def queue_add(body: QueueTaskIn, request: Request) -> dict[str, Any]:
            _require_master(request)
            agent_id = (body.agent_id or "").strip() or None
            dev_id = (body.device_id or "").strip() or None
            if not agent_id and dev_id:
                agent_id = agent_registry.agent_for_device(dev_id) or task_queue.resolve_device_agent(dev_id)
            if not agent_id:
                raise HTTPException(status_code=400, detail="agent_unresolved")
            try:
                task = task_queue.enqueue(method=body.method, agent_id=agent_id, device_id=dev_id,
                                          params=body.params, timeout_s=body.timeout_s,
                                          max_attempts=body.max_attempts, delay_s=body.delay_s)
            except QueueError as exc:
                raise HTTPException(status_code=400, detail=f"{exc.code}: {exc.message}") from exc
            queue_worker.wake()
            return {"ok": True, "task": task}

        @app.get("/queue/tasks", dependencies=[Depends(auth)])
        async def queue_list(request: Request, status: str | None = None, agent_id: str | None = None,
                             limit: int = 100, offset: int = 0) -> dict[str, Any]:
            _require_master(request)
            if status and status not in QUEUE_STATUSES:
                raise HTTPException(status_code=400, detail=f"status 需为 {list(QUEUE_STATUSES)}")
            total, tasks = task_queue.list(status=status, agent_id=agent_id, limit=limit, offset=offset)
            return {"total": total, "tasks": tasks, "stats": task_queue.stats()}

        @app.get("/queue/tasks/{task_id}", dependencies=[Depends(auth)])
        async def queue_get(task_id: str, request: Request) -> dict[str, Any]:
            _require_master(request)
            task = task_queue.get(task_id)
            if task is None:
                raise HTTPException(status_code=404, detail="task_not_found")
            return task

        @app.post("/queue/tasks/{task_id}/cancel", dependencies=[Depends(auth)])
        async def queue_cancel(task_id: str, request: Request) -> dict[str, Any]:
            _require_master(request)
            try:
                task = task_queue.cancel(task_id)
            except QueueError as exc:
                raise HTTPException(status_code=404 if exc.code == "not_found" else 409,
                                    detail=f"{exc.code}: {exc.message}") from exc
            return {"ok": True, "task": task}

        @app.post("/queue/tasks/{task_id}/retry", dependencies=[Depends(auth)])
        async def queue_retry(task_id: str, request: Request) -> dict[str, Any]:
            _require_master(request)
            try:
                task = task_queue.retry(task_id)
            except QueueError as exc:
                raise HTTPException(status_code=404 if exc.code == "not_found" else 409,
                                    detail=f"{exc.code}: {exc.message}") from exc
            queue_worker.wake()
            return {"ok": True, "task": task}

        @app.get("/queue/bindings", dependencies=[Depends(auth)])
        async def queue_bindings(request: Request) -> dict[str, Any]:
            _require_master(request)
            return {"bindings": task_queue.list_bindings()}

    async def _agent_server_handler(agent_id: str, method: str, params: dict[str, Any]) -> Any:
        """Agent → 控制面的反向 RPC：OCR（macOS Vision）/ 找图（OpenCV matchTemplate）。"""
        import base64

        if method == "vision.ocr":
            raw = params.get("image_b64")
            if not raw:
                raise ValueError("缺少 image_b64")
            try:
                image = base64.b64decode(raw)
            except Exception as exc:  # noqa: BLE001
                raise ValueError(f"image_b64 非法: {exc}") from exc
            from phonectl.perceive.ocr import recognize

            langs = params.get("languages", params.get("lang"))
            if isinstance(langs, str):
                seq = tuple(s.strip() for s in langs.split(",") if s.strip())
            elif isinstance(langs, (list, tuple)):
                seq = tuple(str(s) for s in langs if str(s).strip())
            else:
                seq = ("zh-Hans", "en-US")
            if not seq:
                seq = ("zh-Hans", "en-US")
            t0 = time.monotonic()
            blocks = recognize(image, seq)
            out = [{
                "text": b["text"],
                "confidence": round(float(b["confidence"]), 4),
                "bbox": b["bbox"].model_dump() if hasattr(b["bbox"], "model_dump") else dict(b["bbox"]),
            } for b in blocks]
            return {"blocks": out, "count": len(out), "took_ms": int((time.monotonic() - t0) * 1000)}

        if method == "vision.findImage":
            import cv2
            import numpy as np

            raw_screen = params.get("screen_b64")
            raw_tpl = params.get("template_b64")
            if not raw_screen or not raw_tpl:
                raise ValueError("缺少 screen_b64 / template_b64")
            try:
                screen_bytes = base64.b64decode(raw_screen)
                tpl_bytes = base64.b64decode(raw_tpl)
            except Exception as exc:  # noqa: BLE001
                raise ValueError(f"base64 非法: {exc}") from exc
            screen = cv2.imdecode(np.frombuffer(screen_bytes, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
            tpl = cv2.imdecode(np.frombuffer(tpl_bytes, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
            if screen is None or tpl is None or tpl.size == 0:
                raise ValueError("图片解码失败（screen/template 需为 png/jpeg）")
            # 纯色/近似纯色模板对 TM_CCOEFF_NORMED 会得到 NaN/1.0 假阳性 → 直接拒绝
            if float(tpl.std()) < 2.0:
                raise ValueError("模板缺少纹理（纯色/近似纯色无法匹配）")
            sh, sw = screen.shape[:2]
            x0, y0, x1, y1 = 0, 0, sw, sh
            roi = params.get("roi")
            if isinstance(roi, (list, tuple)) and len(roi) >= 4:
                x0 = max(0, min(sw, int(roi[0])))
                y0 = max(0, min(sh, int(roi[1])))
                x1 = max(x0, min(sw, int(roi[0]) + int(roi[2])))
                y1 = max(y0, min(sh, int(roi[1]) + int(roi[3])))
            crop = screen[y0:y1, x0:x1]
            ch, cw = crop.shape[:2]
            th, tw = tpl.shape[:2]
            threshold = float(params.get("threshold", 0.8))
            t0 = time.monotonic()
            best: tuple[float, int, int, int, int, float] | None = None
            for scale in (0.8, 0.9, 1.0, 1.1, 1.25):
                w = max(4, int(round(tw * scale)))
                h = max(4, int(round(th * scale)))
                if w > cw or h > ch:
                    continue
                tpl_r = cv2.resize(tpl, (w, h), interpolation=cv2.INTER_AREA)
                res = cv2.matchTemplate(crop, tpl_r, cv2.TM_CCOEFF_NORMED)
                _, max_val, _, max_loc = cv2.minMaxLoc(res)
                if best is None or max_val > best[0]:
                    best = (float(max_val), int(max_loc[0]) + x0, int(max_loc[1]) + y0, w, h, scale)
            took = int((time.monotonic() - t0) * 1000)
            if best is None:
                return {"found": False, "score": 0.0, "threshold": threshold, "took_ms": took}
            score, x, y, w, h, scale = best
            if score < threshold:
                return {"found": False, "score": round(score, 4), "threshold": threshold, "took_ms": took}
            return {
                "found": True, "score": round(score, 4), "threshold": threshold,
                "x": x, "y": y, "w": w, "h": h, "rect": [x, y, w, h],
                "nx": (x + w / 2.0) / sw, "ny": (y + h / 2.0) / sh,
                "width": sw, "height": sh, "scale": scale, "took_ms": took,
            }

        raise ValueError(f"未知控制面方法: {method}")

    agent_registry.set_server_handler(_agent_server_handler)
    try:
        state.agent_registry = agent_registry  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        pass
    try:
        from phonectl.devices.drivers.agent import AgentDriver

        if not any(isinstance(d, AgentDriver) for d in state.pool.drivers):
            state.pool.drivers.append(AgentDriver(agent_registry))
    except Exception:  # noqa: BLE001
        pass

    @app.exception_handler(DriverError)
    async def _driver_error(_request: Request, exc: DriverError) -> JSONResponse:
        return JSONResponse(status_code=503, content={"ok": False, "detail": str(exc)})

    @app.exception_handler(KeyError)
    async def _unknown_device(_request: Request, exc: KeyError) -> JSONResponse:
        return JSONResponse(status_code=404, content={"ok": False, "detail": str(exc)})

    _SCOPE_PREFIXES = (
        ("/flows", "flows"), ("/runs", "flows"), ("/ui-templates", "devices"),
        ("/agents", "scripts"), ("/devices", "devices"), ("/api/chat", "ai"),
        ("/schedules", "ai"), ("/groups", "devices"), ("/record", "devices"), ("/remote", "scripts"),
    )

    def _required_scope(path: str) -> str | None:
        if path.startswith("/groups/") and "/scripts" in path:
            return "scripts"
        for prefix, scope in _SCOPE_PREFIXES:
            if path == prefix or path.startswith(prefix + "/"):
                return scope
        return None

    async def auth(request: Request) -> None:
        if request.url.path in ("/", "/health", "/metrics", "/designer") or request.url.path.startswith("/web"):
            return
        supplied = (request.headers.get("X-PhoneCtl-Token") or request.query_params.get("token")
                    or request.headers.get("X-API-Key") or request.query_params.get("api_key"))
        if token_ok(token, supplied):
            request.state.principal = {"kind": "master", "role": "master", "scopes": []}
            return
        # 租户 API Key（pck_...）：仅当传入的是 pck_ key 且配置了 tenant_store
        api_key = request.headers.get("X-API-Key") or request.query_params.get("api_key") or ""
        if not api_key and supplied and supplied.startswith("pck_"):
            api_key = supplied
        info = tenant_store.verify_key(api_key) if (tenant_store is not None and api_key) else None
        if info is None:
            raise HTTPException(status_code=401, detail="missing_or_bad_token")
        path = request.url.path
        role = str(info.get("role") or "operator")
        scopes = list(info.get("scopes") or [])
        principal = {"kind": "tenant", "tenant": info["tenant"], "key_id": info["key_id"],
                     "role": role, "scopes": scopes}
        request.state.principal = principal
        if role == "viewer" and request.method not in ("GET", "HEAD", "OPTIONS"):
            raise HTTPException(status_code=403, detail="readonly_role")
        # scope 约束（scopes 为空 = 不限制细粒度，仅受 role/设备归属约束）
        if scopes:
            need = _required_scope(path)
            if need and need not in scopes:
                raise HTTPException(status_code=403, detail=f"missing_scope:{need}")
        # 设备归属检查：/devices/{id}...、/agents/{id}...、/remote/agents/{id}...
        import re as _re

        mr = _re.match(r"^/remote/agents/([^/]+)(?:/|$)", path)
        if mr:
            assert tenant_store is not None
            if not tenant_store.tenant_has_remote_agent(info["tenant"]["id"], mr.group(1)):
                raise HTTPException(status_code=403, detail="remote_agent_forbidden")
        m = _re.match(r"^/(?:devices|agents)/([^/]+)(?:/|$)", path)
        if m:
            dev = m.group(1)
            assert tenant_store is not None
            if not tenant_store.tenant_has_device(info["tenant"]["id"], dev):
                raise HTTPException(status_code=403, detail="device_forbidden")

    _register_queue_routes()

    @app.get("/cluster/status", dependencies=[Depends(auth)])
    async def cluster_status(request: Request) -> dict[str, Any]:
        _require_master(request)
        if presence is None:
            return {"enabled": False, "replica_id": None,
                    "db_backend": os.environ.get("PHONECTL_DB_BACKEND", "sqlite")}
        st = await asyncio.to_thread(presence.status)
        st.update({"enabled": True, "replica_id": replica_id, "replica_url": replica_url,
                   "db_backend": "postgres", "queue": await asyncio.to_thread(task_queue.stats)})
        return st

    # ---- 主控-分控桥：分控注册 / 心跳 / 设备池聚合（2026-12-23）----
    from phonectl.subcontrols import SubControlError, SubControlStore

    sc_path = Path(os.environ.get("PHONECTL_SUBCONTROL_DB")
                   or str(state.cfg.data_root / "subcontrols.db"))
    subcontrols = SubControlStore(sc_path)
    app.state.subcontrols = subcontrols

    def _sc_offline_after() -> float:
        try:
            return float(os.environ.get("PHONECTL_SUBCONTROL_OFFLINE_AFTER", "45"))
        except ValueError:
            return 45.0

    def _sc_raise(exc: SubControlError) -> None:
        status = 404 if exc.code == "not_found" else (401 if exc.code == "unauthorized" else 400)
        raise HTTPException(status_code=status, detail=f"{exc.code}: {exc.message}") from exc

    @app.post("/subcontrols", dependencies=[Depends(auth)])
    async def subcontrol_register(body: SubControlRegisterIn, request: Request) -> dict[str, Any]:
        _require_master(request)
        try:
            return subcontrols.register(body.name, body.url, devices=body.devices,
                                        token=body.token, subcontrol_id=body.subcontrol_id)
        except SubControlError as exc:
            _sc_raise(exc)
            raise  # pragma: no cover

    @app.post("/subcontrols/{subcontrol_id}/heartbeat")
    async def subcontrol_heartbeat(subcontrol_id: str, request: Request,
                                   body: SubControlHeartbeatIn | None = None) -> dict[str, Any]:
        secret = request.headers.get("x-subcontrol-secret", "")
        try:
            return subcontrols.heartbeat(subcontrol_id, secret,
                                         devices=(body.devices if body is not None else None))
        except SubControlError as exc:
            _sc_raise(exc)
            raise  # pragma: no cover

    @app.get("/subcontrols/devices", dependencies=[Depends(auth)])
    async def subcontrol_devices(request: Request) -> dict[str, Any]:
        _require_master(request)
        state.refresh_devices()
        local = [d.model_dump() for d in state.pool.list_devices()]
        rows = subcontrols.aggregate_devices(local, offline_after=_sc_offline_after())
        return {"count": len(rows), "devices": rows, "offline_after": _sc_offline_after()}

    @app.get("/subcontrols", dependencies=[Depends(auth)])
    async def subcontrol_list(request: Request) -> dict[str, Any]:
        _require_master(request)
        items = subcontrols.list(offline_after=_sc_offline_after())
        return {"items": items, "count": len(items), "offline_after": _sc_offline_after()}

    @app.delete("/subcontrols/{subcontrol_id}", dependencies=[Depends(auth)])
    async def subcontrol_delete(subcontrol_id: str, request: Request) -> dict[str, Any]:
        _require_master(request)
        if not subcontrols.delete(subcontrol_id):
            raise HTTPException(status_code=404, detail="not_found")
        return {"ok": True, "id": subcontrol_id}

    @app.post("/subcontrols/{subcontrol_id}/devices/{device_id}/action", dependencies=[Depends(auth)])
    async def subcontrol_action(subcontrol_id: str, device_id: str, body: SubControlActionIn,
                                request: Request) -> Any:
        """主控→分控动作转发（白名单动作：observe/screenshot/tap/tap_text/swipe/type/repair）。"""
        _require_master(request)
        from phonectl.subcontrols import ACTION_ROUTES, _sc_http_forward

        route = ACTION_ROUTES.get(body.action)
        if route is None:
            raise HTTPException(status_code=400,
                                detail=f"unsupported_action: {body.action}（可用: {sorted(ACTION_ROUTES)}）")
        try:
            conn_info = subcontrols.connection_info(subcontrol_id)
        except SubControlError as exc:
            _sc_raise(exc)
            raise  # pragma: no cover
        method, tmpl = route
        url = f"{conn_info['url']}{tmpl.format(device=device_id)}"
        headers: dict[str, str] = {}
        if conn_info["token"]:
            headers["X-PhoneCtl-Token"] = conn_info["token"]
        data = None
        if method == "POST":
            params = dict(body.params or {})
            if body.action == "repair":
                rb = params.pop("rebuild", None)
                if rb is not None:
                    url += f"?rebuild={'true' if rb else 'false'}"
            data = json.dumps(params, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        timeout = max(1.0, float(body.timeout_s) + 5.0)
        try:
            raw = await asyncio.to_thread(_sc_http_forward, url, method, data, headers, timeout)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=502,
                                detail=f"subcontrol_unreachable: {type(exc).__name__}: {exc}") from exc
        status = int(raw["status"])
        content = raw["bytes"]
        ctype = raw.get("content_type") or ""
        if status >= 400:
            detail: Any = content[:300].decode("utf-8", "replace")
            try:
                parsed = json.loads(content.decode("utf-8", "replace"))
                if isinstance(parsed, dict) and "detail" in parsed:
                    detail = parsed["detail"]
            except Exception:  # noqa: BLE001
                pass
            if status in (400, 401, 403, 404, 409, 422):
                raise HTTPException(status_code=status, detail=detail)
            raise HTTPException(status_code=502, detail=f"subcontrol_http_{status}: {detail}")
        if body.action == "screenshot":
            media = ctype.split(";")[0].strip() or "application/octet-stream"
            return Response(content=content, media_type=media)
        try:
            parsed = json.loads(content.decode("utf-8", "replace")) if content else None
        except Exception:  # noqa: BLE001
            parsed = content.decode("utf-8", "replace")
        return {"ok": True, "subcontrol_id": subcontrol_id, "device_id": device_id,
                "action": body.action, "result": parsed}

    def _subcontrol_json_forward(conn_info: dict[str, Any], method: str, path: str,
                                 payload: Any, timeout: float = 30.0) -> Any:
        """主控→分控 JSON 转发：4xx 原样透传、5xx→502、不可达→502。"""
        from phonectl.subcontrols import _sc_http_forward

        url = f"{conn_info['url']}{path}"
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if conn_info["token"]:
            headers["X-PhoneCtl-Token"] = conn_info["token"]
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        try:
            raw = _sc_http_forward(url, method, data, headers, timeout)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=502,
                                detail=f"subcontrol_unreachable: {type(exc).__name__}: {exc}") from exc
        status = int(raw["status"])
        content = raw["bytes"]
        parsed: Any = None
        try:
            parsed = json.loads(content.decode("utf-8", "replace")) if content else None
        except Exception:  # noqa: BLE001
            parsed = content.decode("utf-8", "replace")
        if status >= 400:
            detail: Any = content[:300].decode("utf-8", "replace")
            if isinstance(parsed, dict) and "detail" in parsed:
                detail = parsed["detail"]
            if status in (400, 401, 403, 404, 409, 422):
                raise HTTPException(status_code=status, detail=detail)
            raise HTTPException(status_code=502, detail=f"subcontrol_http_{status}: {detail}")
        return parsed

    @app.post("/subcontrols/{subcontrol_id}/actions", dependencies=[Depends(auth)])
    async def subcontrol_batch_action(subcontrol_id: str, body: SubControlBatchIn,
                                      request: Request) -> dict[str, Any]:
        """主控→分控批量动作 fanout（白名单动作；逐设备结果，不因单台失败中断）。"""
        _require_master(request)
        import base64 as _b64
        import random as _random
        import time as _time
        from concurrent.futures import ThreadPoolExecutor

        from phonectl.subcontrols import ACTION_ROUTES, _sc_http_forward

        route = ACTION_ROUTES.get(body.action)
        if route is None:
            raise HTTPException(status_code=400,
                                detail=f"unsupported_action: {body.action}（可用: {sorted(ACTION_ROUTES)}）")
        try:
            conn_info = subcontrols.connection_info(subcontrol_id)
        except SubControlError as exc:
            _sc_raise(exc)
            raise  # pragma: no cover
        method, tmpl = route
        devs: list[str] = []
        for d in body.device_ids:
            s = str(d).strip()
            if s and s not in devs:
                devs.append(s)
        if not devs:
            raise HTTPException(status_code=400, detail="device_ids 不能为空")
        timeout = max(1.0, float(body.timeout_s) + 5.0)

        def _one(device_id: str) -> dict[str, Any]:
            if body.jitter_ms > 0:
                _time.sleep(_random.uniform(0.0, body.jitter_ms / 1000.0))
            url = f"{conn_info['url']}{tmpl.format(device=device_id)}"
            headers: dict[str, str] = {}
            if conn_info["token"]:
                headers["X-PhoneCtl-Token"] = conn_info["token"]
            data = None
            if method == "POST":
                params = dict(body.params or {})
                if body.action == "repair":
                    rb = params.pop("rebuild", None)
                    if rb is not None:
                        url += f"?rebuild={'true' if rb else 'false'}"
                data = json.dumps(params, ensure_ascii=False).encode("utf-8")
                headers["Content-Type"] = "application/json"
            try:
                raw = _sc_http_forward(url, method, data, headers, timeout)
            except Exception as exc:  # noqa: BLE001
                return {"device_id": device_id, "ok": False, "status": 0,
                        "error": f"subcontrol_unreachable: {type(exc).__name__}: {exc}"}
            status = int(raw["status"])
            content = raw["bytes"]
            if status >= 400:
                try:
                    parsed = json.loads(content.decode("utf-8", "replace"))
                    detail = parsed.get("detail") if isinstance(parsed, dict) and "detail" in parsed else parsed
                except Exception:  # noqa: BLE001
                    detail = content[:300].decode("utf-8", "replace")
                return {"device_id": device_id, "ok": False, "status": status, "error": detail}
            if body.action == "screenshot":
                return {"device_id": device_id, "ok": True, "status": status,
                        "content_type": raw.get("content_type") or "application/octet-stream",
                        "image_b64": _b64.b64encode(content).decode("ascii")}
            try:
                parsed = json.loads(content.decode("utf-8", "replace")) if content else None
            except Exception:  # noqa: BLE001
                parsed = content.decode("utf-8", "replace")
            return {"device_id": device_id, "ok": True, "status": status, "result": parsed}

        def _run_all() -> list[dict[str, Any]]:
            with ThreadPoolExecutor(max_workers=max(1, min(body.max_workers, len(devs)))) as pool:
                return list(pool.map(_one, devs))

        results = await asyncio.to_thread(_run_all)
        succeeded = sum(1 for r in results if r["ok"])
        return {"ok": succeeded == len(results), "subcontrol_id": subcontrol_id,
                "action": body.action, "total": len(results), "succeeded": succeeded,
                "failed": len(results) - succeeded, "results": results}

    @app.post("/subcontrols/{subcontrol_id}/flows", dependencies=[Depends(auth)])
    async def subcontrol_flow_push(subcontrol_id: str, body: SubControlFlowIn,
                                   request: Request) -> dict[str, Any]:
        """把流程定义下发到分控（/flows/save；master token 调分控自身 token）。"""
        _require_master(request)
        name = body.name or str(body.flow.get("name") or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail="缺少流程名")
        data = {k: v for k, v in body.flow.items() if k != "name"}
        try:
            parse_flow({"name": name, **data})
        except FlowError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        try:
            conn_info = subcontrols.connection_info(subcontrol_id)
        except SubControlError as exc:
            _sc_raise(exc)
            raise  # pragma: no cover
        res = await asyncio.to_thread(
            _subcontrol_json_forward, conn_info, "POST", "/flows/save",
            {"name": name, "flow": data}, 30.0)
        return {"ok": True, "subcontrol_id": subcontrol_id, "name": name, "result": res}

    @app.post("/subcontrols/{subcontrol_id}/flows/{flow_name}/run", dependencies=[Depends(auth)])
    async def subcontrol_flow_run(subcontrol_id: str, flow_name: str, body: SubControlFlowRunIn,
                                  request: Request) -> dict[str, Any]:
        """在分控上按设备列表批量运行已下发流程（分控 /groups/_subcontrol/run）。"""
        _require_master(request)
        try:
            conn_info = subcontrols.connection_info(subcontrol_id)
        except SubControlError as exc:
            _sc_raise(exc)
            raise  # pragma: no cover
        payload = {"device_ids": body.device_ids, "flow": flow_name, "vars": body.vars,
                   "jitter_ms": body.jitter_ms, "max_workers": body.max_workers}
        res = await asyncio.to_thread(
            _subcontrol_json_forward, conn_info, "POST", "/groups/_subcontrol/run", payload,
            max(1.0, float(body.timeout_s)))
        return {"ok": True, "subcontrol_id": subcontrol_id, "flow": flow_name, "result": res}

    # ---- 远程 agent（出站 WSS）----
    @app.websocket("/agent/ws")
    async def agent_ws(ws: WebSocket) -> None:
        if not token_ok(token, ws.query_params.get("token")):
            await ws.close(code=1008)
            return
        name = ws.query_params.get("name") or "agent"
        await ws.accept()
        agent_id: str | None = None

        async def send(text: str) -> None:
            await ws.send_text(text)

        try:
            while True:
                raw = await ws.receive_text()
                try:
                    msg = json.loads(raw)
                except Exception:  # noqa: BLE001
                    continue
                kind = msg.get("type")
                if kind == "register":
                    import uuid

                    agent_id = str(msg.get("agent_id") or f"{name}-{uuid.uuid4().hex[:6]}")
                    registry.register(agent_id, str(msg.get("name") or name), send,
                                      msg.get("devices") or [])
                    if presence is not None:
                        try:
                            await asyncio.to_thread(presence.agent_connected, agent_id, replica_id,
                                                    _presence_devices(msg.get("devices")))
                        except Exception:  # noqa: BLE001
                            pass
                    await ws.send_text(json.dumps({"type": "registered", "agent_id": agent_id}))
                elif kind == "result":
                    if agent_id:
                        registry.resolve(agent_id, msg)
                elif kind == "ping":
                    await ws.send_text(json.dumps({"type": "pong"}))
        except WebSocketDisconnect:
            pass
        finally:
            if agent_id:
                registry.unregister(agent_id)
                if presence is not None:
                    cleanup = asyncio.create_task(
                        asyncio.to_thread(presence.agent_disconnected, agent_id, replica_id))
                    cleanup.add_done_callback(lambda _t: None)
                    try:
                        await asyncio.shield(cleanup)
                    except asyncio.CancelledError:
                        raise
                    except Exception:  # noqa: BLE001
                        pass

    def _tenant_remote_ctx(request: Request) -> tuple[set[str] | None, set[str] | None]:
        p = getattr(request.state, "principal", None)
        if p and p.get("kind") == "tenant" and tenant_store is not None:
            tid = str(p["tenant"]["id"])
            return set(tenant_store.list_tenant_devices(tid)), set(tenant_store.list_remote_agents(tid))
        return None, None

    def _filter_remote_devices(devices: Any, bound: set[str] | None) -> Any:
        if bound is None or not isinstance(devices, list):
            return devices
        out = []
        for d in devices:
            did = str(d.get("id") if isinstance(d, dict) else d)
            if did in bound:
                out.append(d)
        return out

    @app.get("/remote/agents", dependencies=[Depends(auth)])
    async def remote_agents(request: Request) -> list[dict[str, Any]]:
        bound_devs, bound_agents = _tenant_remote_ctx(request)
        agents = registry.list_agents()
        if bound_agents is None:
            return agents
        out = []
        for a in agents:
            if str(a.get("agent_id") or "") not in bound_agents:
                continue
            a = dict(a)
            a["devices"] = _filter_remote_devices(a.get("devices") or [], bound_devs)
            out.append(a)
        return out

    # 租户可调用的远程方法白名单：优先租户级 remote_methods，其次 env，最后默认只读集合
    _TENANT_REMOTE_DEFAULT_METHODS = ("list_devices", "observe", "find", "wait_text", "screenshot", "flows_list")

    def _tenant_remote_methods(tenant: dict[str, Any] | None = None) -> set[str]:
        if tenant is not None and tenant.get("remote_methods") is not None:
            return {str(x) for x in tenant["remote_methods"]}
        raw = os.environ.get("PHONECTL_TENANT_REMOTE_METHODS")
        items = raw.split(",") if raw is not None else list(_TENANT_REMOTE_DEFAULT_METHODS)
        return {s.strip() for s in items if s.strip()}

    @app.post("/remote/agents/{agent_id}/call", dependencies=[Depends(auth)])
    async def remote_call(agent_id: str, body: RemoteCallIn, request: Request) -> dict[str, Any]:
        principal = getattr(request.state, "principal", None)
        tenant_obj = principal.get("tenant") if principal and principal.get("kind") == "tenant" else None
        bound_devs, _ = _tenant_remote_ctx(request)
        if bound_devs is not None:
            if str(body.method) not in _tenant_remote_methods(tenant_obj):
                raise HTTPException(status_code=403, detail="remote_method_forbidden")
            params = body.params or {}
            ids: list[str] = []
            if params.get("device_id") is not None:
                ids.append(str(params["device_id"]))
            if params.get("device") is not None:
                ids.append(str(params["device"]))
            if isinstance(params.get("device_ids"), list):
                ids.extend(str(x) for x in params["device_ids"])
            if any(i not in bound_devs for i in ids):
                raise HTTPException(status_code=403, detail="device_forbidden")
        lease = _quota_acquire(request)
        try:
            result = await registry.call(agent_id, body.method, body.params, timeout=body.timeout)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (TimeoutError, asyncio.TimeoutError) as exc:
            raise HTTPException(status_code=504, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        finally:
            _quota_release(lease)
        return {"ok": True, "result": result}

    @app.get("/remote/agents/{agent_id}/devices", dependencies=[Depends(auth)])
    async def remote_devices(agent_id: str, request: Request) -> dict[str, Any]:
        _, bound_devs = _tenant_remote_ctx(request)
        try:
            result = await registry.call(agent_id, "list_devices", {}, timeout=15)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (TimeoutError, asyncio.TimeoutError) as exc:
            raise HTTPException(status_code=504, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {"agent_id": agent_id, "devices": _filter_remote_devices(result, bound_devs)}

    # ---- Agent RPC v1（设备端 Agent 出站 WSS；见 docs/protocol/agent-v1.md）----
    @app.websocket("/agent/v2/ws")
    async def agent_v2_ws(ws: WebSocket) -> None:
        if not token_ok(token, ws.query_params.get("token")):
            await ws.close(code=1008)
            return
        await ws.accept()
        agent_id: str | None = None

        async def send_json(msg: dict[str, Any]) -> None:
            await ws.send_json(msg)

        async def send_bytes(data: bytes) -> None:
            await ws.send_bytes(data)

        try:
            raw = await ws.receive_text()
            try:
                hello = parse_message(raw)
            except ProtocolError as exc:
                await ws.send_json({"type": "error", "error": {"code": ErrorCode.BAD_REQUEST.value,
                                                                "message": str(exc)}})
                await ws.close(code=1003)
                return
            if not isinstance(hello, Hello):
                await ws.send_json({"type": "error", "error": {
                    "code": ErrorCode.BAD_REQUEST.value,
                    "message": "首包必须是 hello",
                }})
                await ws.close(code=1003)
                return
            agent_id = hello.agent_id
            agent_registry.register(hello, send_json=send_json, send_bytes=send_bytes)
            for _dev in hello.devices:
                task_queue.bind_device(_dev.id, agent_id)
            if presence is not None:
                try:
                    await asyncio.to_thread(
                        presence.agent_connected, agent_id, replica_id,
                        [{"id": str(d.id), "platform": str(getattr(d, "platform", ""))} for d in hello.devices])
                except Exception:  # noqa: BLE001
                    pass
            queue_worker.wake()
            await ws.send_json({"type": "hello_ack", "agent_id": agent_id, "heartbeat_s": 15})
            while True:
                message = await ws.receive()
                if message.get("type") == "websocket.disconnect":
                    break
                if message.get("bytes") is not None:
                    try:
                        agent_registry.handle_binary(agent_id, bytes(message["bytes"]))
                    except ProtocolError as exc:
                        await ws.send_json({"type": "error", "error": {
                            "code": ErrorCode.BAD_REQUEST.value, "message": str(exc)}})
                    continue
                data = message.get("text") or ""
                try:
                    out = await agent_registry.handle_message(agent_id, data)
                except ProtocolError as exc:
                    await ws.send_json({"type": "error", "error": {
                        "code": ErrorCode.BAD_REQUEST.value, "message": str(exc)}})
                    continue
                if out is not None:
                    await ws.send_json(out)
        except WebSocketDisconnect:
            pass
        finally:
            if agent_id:
                agent_registry.unregister(agent_id)
                if presence is not None:
                    # shield：连接关闭时任务可能被立即取消；清理交给后台线程完成，避免归属记录残留
                    cleanup = asyncio.create_task(
                        asyncio.to_thread(presence.agent_disconnected, agent_id, replica_id))
                    cleanup.add_done_callback(lambda _t: None)
                    try:
                        await asyncio.shield(cleanup)
                    except asyncio.CancelledError:
                        raise
                    except Exception:  # noqa: BLE001
                        pass

    @app.get("/agents", dependencies=[Depends(auth)])
    async def agents_list(request: Request) -> dict[str, Any]:
        p = getattr(request.state, "principal", None)
        agents = agent_registry.list_agents()
        if p and p.get("kind") == "tenant" and tenant_store is not None:
            allowed = set(tenant_store.list_tenant_devices(p["tenant"]["id"]))
            agents = [a for a in agents if str(a.get("agent_id") or a.get("device_id") or "") in allowed]
        return {"agents": agents}

    @app.get("/agents/{agent_id}", dependencies=[Depends(auth)])
    async def agent_get(agent_id: str) -> dict[str, Any]:
        info = agent_registry.get(agent_id)
        if info is None:
            raise HTTPException(status_code=404, detail=f"未知 agent: {agent_id}")
        return info

    @app.get("/agents/{agent_id}/events", dependencies=[Depends(auth)])
    async def agent_events(agent_id: str, limit: int = 50, event: str | None = None) -> dict[str, Any]:
        """Agent 事件历史（日志/脚本开始结束等）；?event=log 过滤事件名，limit 1..500。"""
        if agent_registry.get(agent_id) is None:
            raise HTTPException(status_code=404, detail=f"未知 agent: {agent_id}")
        limit = max(1, min(int(limit), 500))
        items = agent_registry.events(agent_id, limit=500 if event else limit)
        if event:
            items = [e for e in items if e.get("event") == event][-limit:]
        return {"events": items}

    async def _agent_call(agent_id: str, method: str, params: dict[str, Any] | None = None,
                          timeout: float = 30.0) -> Any:
        try:
            return await agent_registry.call(agent_id, method, params or {}, timeout=timeout)
        except (KeyError, AgentOfflineError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (asyncio.TimeoutError, AgentTimeoutError) as exc:
            raise HTTPException(status_code=504, detail=str(exc)) from exc
        except AgentCallError as exc:
            raise HTTPException(status_code=502, detail={"code": exc.code, "message": exc.message}) from exc
        except AgentError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.get("/agents/{agent_id}/scripts", dependencies=[Depends(auth)])
    async def agent_scripts_list(agent_id: str) -> dict[str, Any]:
        return await _agent_call(agent_id, "script.list", {})

    @app.get("/agents/{agent_id}/scripts/{script_id}", dependencies=[Depends(auth)])
    async def agent_script_status(agent_id: str, script_id: str) -> dict[str, Any]:
        return await _agent_call(agent_id, "script.status", {"script_id": script_id})

    @app.post("/agents/{agent_id}/scripts/{script_id}/start", dependencies=[Depends(auth)])
    async def agent_script_start(agent_id: str, script_id: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        params: dict[str, Any] = {"script_id": script_id}
        if body and body.get("params") is not None:
            params["params"] = body["params"]
        return await _agent_call(agent_id, "script.start", params)

    @app.post("/agents/{agent_id}/scripts/{script_id}/stop", dependencies=[Depends(auth)])
    async def agent_script_stop(agent_id: str, script_id: str) -> dict[str, Any]:
        return await _agent_call(agent_id, "script.stop", {"script_id": script_id})

    @app.get("/agents/{agent_id}/events/stream", dependencies=[Depends(auth)])
    async def agent_events_stream(request: Request, agent_id: str) -> EventSourceResponse:
        """SSE 实时事件流（只推送连接之后的新事件；data 为事件 JSON，含 id/event/payload）。"""
        if agent_registry.get(agent_id) is None:
            raise HTTPException(status_code=404, detail=f"未知 agent: {agent_id}")

        async def gen():
            last = max((int(e.get("id") or 0) for e in agent_registry.events(agent_id, limit=500)), default=0)
            while True:
                if await request.is_disconnected():
                    break
                items = agent_registry.events(agent_id, limit=200)
                for e in items:
                    eid = int(e.get("id") or 0)
                    if eid <= last:
                        continue
                    last = eid
                    yield {"data": json.dumps(e, ensure_ascii=False)}
                await asyncio.sleep(0.2)

        return EventSourceResponse(gen(), ping=15)

    async def _execute_agent_script(
        agent_id: str, *, source: str | None, script_id: str | None,
        params: dict[str, Any] | str | None, timeout_ms: int, wait_s: float,
        encrypt: bool, sid: str | None = None,
    ) -> dict[str, Any]:
        """单 Agent 脚本执行核心：load(可选) → start → 等待至多 wait_s → 状态+日志/事件。"""
        if agent_registry.get(agent_id) is None:
            raise HTTPException(status_code=404, detail=f"未知 agent: {agent_id}")
        if not source and not script_id:
            raise HTTPException(status_code=400, detail="必须提供 source（源码）或已加载的 script_id")
        sid = sid or script_id or f"run-{uuid.uuid4().hex[:8]}"
        if source is not None:
            source_to_send = source
            if encrypt:
                from phonectl.script_crypto import ScriptCryptoError, encrypt_source

                try:
                    source_to_send = encrypt_source(source, state.cfg.script_key)
                except ScriptCryptoError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
            load_params: dict[str, Any] = {
                "script_id": sid, "source": source_to_send, "timeout_ms": timeout_ms,
            }
            if params is not None:
                load_params["params"] = params
            await _agent_call(agent_id, "script.load", load_params)
        start_params: dict[str, Any] = {"script_id": sid}
        if source is None and params is not None:
            start_params["params"] = params
        start_iso = datetime.now().isoformat(timespec="seconds")
        await _agent_call(agent_id, "script.start", start_params)
        status: dict[str, Any] = {}
        deadline = time.monotonic() + wait_s
        while True:
            status = await _agent_call(agent_id, "script.status", {"script_id": sid}) or {}
            if not status.get("running") or time.monotonic() >= deadline:
                break
            if wait_s <= 0:
                break
            await asyncio.sleep(0.15)
        events = [e for e in agent_registry.events(agent_id, limit=500)
                  if (e.get("payload") or {}).get("script_id") == sid and str(e.get("ts", "")) >= start_iso]
        logs = [str((e.get("payload") or {}).get("line", "")) for e in events if e.get("event") == "log"]
        return {
            "script_id": sid,
            "state": status.get("state"),
            "running": status.get("running", False),
            "result": status.get("result"),
            "error": status.get("error"),
            "duration_ms": status.get("duration_ms"),
            "logs": logs,
            "events": events,
        }

    def _resolve_group_agents(device_ids: list[str]) -> tuple[list[str], list[dict[str, Any]]]:
        """把设备 id/agent id 解析成在线 Agent；空列表=全部在线 Agent。返回 (agents, 无法解析条目)。"""
        if not device_ids:
            return [a["agent_id"] for a in agent_registry.list_agents()], []
        agents: list[str] = []
        skipped: list[dict[str, Any]] = []
        for did in device_ids:
            aid = agent_registry.agent_for_device(did)
            if aid is None and agent_registry.get(did) is not None:
                aid = did
            if aid is None and did.startswith("android-") and agent_registry.get(did) is not None:
                aid = did
            if aid is None or agent_registry.get(aid) is None:
                skipped.append({"device_id": did, "ok": False, "error": "非在线 Agent 设备"})
                continue
            if aid not in agents:
                agents.append(aid)
        return agents, skipped

    @app.post("/agents/{agent_id}/scripts/run", dependencies=[Depends(auth)])
    async def agent_script_run(agent_id: str, body: AgentScriptRunIn) -> dict[str, Any]:
        """一键下发 JS 脚本：load(可选) → start → 等待至多 wait_s → 返回状态 + 本次日志/事件。"""
        return await _execute_agent_script(
            agent_id, source=body.source, script_id=body.script_id, params=body.params,
            timeout_ms=body.timeout_ms, wait_s=body.wait_s, encrypt=body.encrypt)

    @app.post("/groups/{group}/scripts/run", dependencies=[Depends(auth)])
    async def group_scripts_run(group: str, body: GroupScriptRunIn, request: Request) -> dict[str, Any]:
        """群控批量脚本：同一 script_id 下发到多台 Agent（并发 + 可选错峰），逐台返回结果。"""
        if not body.source and not body.script_id:
            raise HTTPException(status_code=400, detail="必须提供 source（源码）或已加载的 script_id")
        if body.encrypt and body.source is not None and not state.cfg.script_key:
            raise HTTPException(status_code=400, detail="未配置脚本加密密钥（PHONECTL_SCRIPT_KEY）")
        dids = _group_targets(group, body.device_ids, request)
        agents, skipped = _resolve_group_agents(dids)
        if not agents:
            raise HTTPException(status_code=400, detail="没有可执行的在线 Agent 设备（仅 Android/iOS Agent 支持脚本）")
        sid = body.script_id or f"grp-{uuid.uuid4().hex[:8]}"
        sem = asyncio.Semaphore(body.max_workers)

        async def run_one(idx: int, aid: str) -> dict[str, Any]:
            if body.jitter_ms > 0 and idx > 0:
                await asyncio.sleep(min(body.jitter_ms * idx, 10000) / 1000.0)
            async with sem:
                try:
                    res = await _execute_agent_script(
                        aid, source=body.source, script_id=body.script_id if body.source is None else None,
                        params=body.params, timeout_ms=body.timeout_ms, wait_s=body.wait_s,
                        encrypt=body.encrypt, sid=sid)
                    res.update({"agent_id": aid, "ok": True})
                    return res
                except HTTPException as exc:
                    return {"agent_id": aid, "ok": False, "script_id": sid, "state": "error",
                            "error": exc.detail, "logs": [], "events": []}
                except Exception as exc:  # noqa: BLE001
                    return {"agent_id": aid, "ok": False, "script_id": sid, "state": "error",
                            "error": str(exc), "logs": [], "events": []}

        lease = _quota_acquire(request)
        try:
            results = await asyncio.gather(*[run_one(i, aid) for i, aid in enumerate(agents)])
        finally:
            _quota_release(lease)
        all_results = list(results) + skipped
        ok_count = sum(1 for r in all_results if r.get("ok"))
        return {
            "group": group, "script_id": sid, "total": len(all_results),
            "ok": ok_count, "failed": len(all_results) - ok_count, "results": all_results,
        }

    @app.post("/groups/{group}/scripts/stop", dependencies=[Depends(auth)])
    async def group_scripts_stop(group: str, body: GroupScriptStopIn, request: Request) -> dict[str, Any]:
        dids = _group_targets(group, body.device_ids, request)
        agents, skipped = _resolve_group_agents(dids)
        if not agents:
            raise HTTPException(status_code=400, detail="没有可执行的在线 Agent 设备")

        async def stop_one(aid: str) -> dict[str, Any]:
            try:
                res = await _agent_call(aid, "script.stop", {"script_id": body.script_id})
                return {"agent_id": aid, "ok": True, "result": res}
            except HTTPException as exc:
                return {"agent_id": aid, "ok": False, "error": exc.detail}

        lease = _quota_acquire(request)
        try:
            results = await asyncio.gather(*[stop_one(aid) for aid in agents])
        finally:
            _quota_release(lease)
        all_results = list(results) + skipped
        return {"group": group, "script_id": body.script_id,
                "ok": sum(1 for r in all_results if r.get("ok")),
                "failed": sum(1 for r in all_results if not r.get("ok")),
                "results": all_results}

    @app.post("/agents/{agent_id}/call", dependencies=[Depends(auth)])
    async def agent_call(agent_id: str, body: RemoteCallIn) -> dict[str, Any]:
        try:
            result = await agent_registry.call(agent_id, body.method, body.params, timeout=body.timeout)
        except (KeyError, AgentOfflineError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (asyncio.TimeoutError, AgentTimeoutError) as exc:
            raise HTTPException(status_code=504, detail=str(exc)) from exc
        except AgentCallError as exc:
            raise HTTPException(status_code=502, detail={"code": exc.code, "message": exc.message}) from exc
        except AgentError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {"ok": True, "result": result}

    @app.post("/agents/{agent_id}/event", dependencies=[Depends(auth)])
    async def agent_event_push(agent_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """调试/测试用：模拟 Agent 推送事件到注册表（不占 WS 通道）。"""
        if agent_registry.get(agent_id) is None:
            raise HTTPException(status_code=404, detail=f"未知 agent: {agent_id}")
        msg = {"type": "event", **body}
        try:
            await agent_registry.handle_message(agent_id, msg)
        except ProtocolError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True}

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {"ok": True, "version": __version__, "mcp_port": state.cfg.mcp_port}

    # ---- 客户端（桌面 app）：环境自检 / 更新 / AI 设置（仅 master token）----
    from phonectl.ai.llm import llm_settings_public as llm_public
    from phonectl.ai.llm import save_llm_settings as _save_llm_settings

    def _client_save_llm(api_key: str, base_url: str, model: str, data_root: Path) -> None:
        _save_llm_settings({"api_key": api_key, "base_url": base_url, "model": model}, data_root)

    @app.get("/client/status", dependencies=[Depends(auth)])
    def client_status(request: Request) -> dict[str, Any]:
        _require_master(request)
        res = state.client_status()
        res["token_configured"] = bool(token) or (Path(state.cfg.data_root) / "token").is_file()
        res["llm"] = llm_public(Path(state.cfg.data_root))
        return res

    @app.get("/client/llm", dependencies=[Depends(auth)])
    def client_llm_get(request: Request) -> dict[str, Any]:
        _require_master(request)
        return llm_public(Path(state.cfg.data_root))

    @app.put("/client/llm", dependencies=[Depends(auth)])
    def client_llm_put(body: ClientLlmIn, request: Request) -> dict[str, Any]:
        _require_master(request)
        _client_save_llm(body.api_key, body.base_url, body.model, Path(state.cfg.data_root))
        return llm_public(Path(state.cfg.data_root))

    # ---- 客户端：更新（检查 / 下载 / 安装）----
    from phonectl import client_update as _cu
    from phonectl import platforms as _platforms
    from phonectl import upgrade as _upgrade
    # ---- 客户端：更新（检查 / 下载 / 安装）----
    def _updates_dir() -> Path:
        d = Path(state.cfg.data_root) / "updates"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _downloaded_package() -> dict[str, Any] | None:
        d = Path(state.cfg.data_root) / "updates"
        if not d.is_dir():
            return None
        files = [p for p in d.iterdir() if p.is_file() and not p.name.startswith(".")]
        if not files:
            return None
        p = max(files, key=lambda x: x.stat().st_mtime)
        return {"path": str(p), "name": p.name, "size": p.stat().st_size}

    @app.get("/client/update", dependencies=[Depends(auth)])
    def client_update_check(request: Request) -> dict[str, Any]:
        _require_master(request)
        base = {"manifest_configured": _cu.manifest_configured(), "downloaded": _downloaded_package(),
                "platform": _upgrade.platform_key(), "frozen": _platforms.is_frozen()}
        try:
            res = _cu.check()
        except _cu.UpdateError as exc:
            return {"ok": False, "error": exc.code, "message": exc.message, **base}
        return {**res, **base, "ok": True}

    @app.post("/client/update/download", dependencies=[Depends(auth)])
    def client_update_download(request: Request) -> dict[str, Any]:
        _require_master(request)
        try:
            chk = _cu.check()
        except _cu.UpdateError as exc:
            raise HTTPException(status_code=400, detail=f"{exc.code}: {exc.message}") from exc
        art = chk.get("artifact")
        if not art:
            raise HTTPException(status_code=400, detail="no_artifact: manifest 里没有当前平台的下载地址")
        try:
            res = _cu.download(art, _updates_dir(), base=str(chk.get("source") or ""))
        except _cu.UpdateError as exc:
            raise HTTPException(status_code=400, detail=f"{exc.code}: {exc.message}") from exc
        res["latest"] = chk.get("latest")
        res["sha256_expected"] = str(art.get("sha256") or "")
        return res

    @app.post("/client/update/apply", dependencies=[Depends(auth)])
    def client_update_apply(body: ClientUpdateApplyIn, request: Request) -> dict[str, Any]:
        _require_master(request)
        if not _platforms.is_frozen():
            raise HTTPException(status_code=400,
                                detail="not_packaged: 源码/仓库模式不支持自替换，请用 `phonectl client update --download` 手工安装")
        upd_dir = _updates_dir().resolve()
        target: Path | None = None
        if body.path:
            cand = Path(body.path).expanduser().resolve()
            try:
                cand.relative_to(upd_dir)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail="bad_path: 只能安装数据目录 updates/ 下的安装包") from exc
            target = cand if cand.is_file() else None
        else:
            dl = _downloaded_package()
            target = Path(dl["path"]) if dl else None
        if target is None:
            raise HTTPException(status_code=400, detail="no_package: 还没有下载更新包（先点「下载更新」）")
        try:
            res = _cu.apply_update_package(target, data_dir=Path(state.cfg.data_root), wait_pids=[os.getpid()])
        except _cu.UpdateError as exc:
            raise HTTPException(status_code=400, detail=f"{exc.code}: {exc.message}") from exc
        import signal as _signal

        def _bye() -> None:
            time.sleep(1.0)
            try:
                os.kill(os.getpid(), _signal.SIGTERM)
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=_bye, daemon=True).start()
        res["restarting"] = True
        return res

    def _groups_root(request: Request) -> tuple[Path, set[str] | None]:
        p = getattr(request.state, "principal", None)
        if p and p.get("kind") == "tenant" and tenant_store is not None:
            tid = str(p["tenant"]["id"])
            return state.cfg.data_root / "tenants" / tid, set(tenant_store.list_tenant_devices(tid))
        return state.cfg.data_root, None

    def _groups_shared_scope(request: Request) -> str:
        p = getattr(request.state, "principal", None)
        if p and p.get("kind") == "tenant" and tenant_store is not None:
            return f"tenant:{p['tenant']['id']}"
        return "master"

    def _groups_put_shared(request: Request, data: dict[str, Any]) -> dict[str, Any]:
        config_store.put_json("groups", _groups_shared_scope(request), data)
        return data

    # ---- 租户并发配额（max_concurrency，进程内租约；master 不受限）----
    _quota_lock = threading.Lock()
    _quota_active: dict[str, int] = {}
    _quota_leases: dict[str, str] = {}
    _quota_keepers: dict[str, Any] = {}

    def _quota_acquire(request: Request) -> str | None:
        p = getattr(request.state, "principal", None)
        if not (p and p.get("kind") == "tenant"):
            return None
        t = p["tenant"]
        tid = str(t["id"])
        if tenant_store is None:
            if presence is not None:
                # 多副本模式禁止进程内配额回退（跨副本会超额）
                raise HTTPException(status_code=503, detail={
                    "code": "cluster_quota_store_required",
                    "message": "多副本模式需要配置 PHONECTL_TENANT_DB/PHONECTL_CLOUD_DB（共享租约）"})
            return None
        if tenant_store is not None:
            from services.cloud.tenant_store import LeaseKeeper

            ttl = float(os.environ.get("PHONECTL_TENANT_LEASE_TTL", "900"))
            res = tenant_store.acquire_lease(tid, kind="control", ttl=ttl)
            if not res.get("ok"):
                code = str(res.get("code") or "error")
                if code == "concurrency_limit_reached":
                    raise HTTPException(status_code=429, detail={
                        "code": "concurrency_limit_reached", "limit": res.get("limit"),
                        "active": res.get("active")})
                if code == "disabled":
                    raise HTTPException(status_code=403, detail="tenant_disabled")
                if code == "expired":
                    raise HTTPException(status_code=403, detail="tenant_expired")
                if code == "not_found":
                    raise HTTPException(status_code=403, detail="tenant_not_found")
                raise HTTPException(status_code=429, detail={"code": code, "message": res.get("message")})
            token = "db:" + str(res["lease_id"])
            keeper = LeaseKeeper(tenant_store, str(res["lease_id"]), ttl=ttl, name="tenant-lease-renew").start()
            with _quota_lock:
                _quota_keepers[token] = keeper
            return token
        limit = int(t.get("max_concurrency") or 1)
        with _quota_lock:
            cur = _quota_active.get(tid, 0)
            if cur >= limit:
                raise HTTPException(status_code=429, detail={
                    "code": "concurrency_limit_reached", "limit": limit, "active": cur})
            _quota_active[tid] = cur + 1
            token = uuid.uuid4().hex
            _quota_leases[token] = tid
        return token

    def _quota_release(token: str | None) -> None:
        if not token:
            return
        if token.startswith("db:"):
            with _quota_lock:
                keeper = _quota_keepers.pop(token, None)
            if keeper is not None:
                keeper.stop()
            if tenant_store is not None:
                tenant_store.release_lease(token[3:])
            return
        with _quota_lock:
            tid = _quota_leases.pop(token, None)
            if tid is None:
                return
            left = _quota_active.get(tid, 1) - 1
            if left <= 0:
                _quota_active.pop(tid, None)
            else:
                _quota_active[tid] = left

    def _quota_watch(token: str | None, done_event: Any) -> None:
        if not token:
            return

        def waiter() -> None:
            try:
                done_event.wait()
            finally:
                try:
                    _quota_release(token)
                except Exception:  # noqa: BLE001
                    pass

        threading.Thread(target=waiter, daemon=True, name="tenant-quota").start()

    @app.get("/devices", dependencies=[Depends(auth)])
    async def devices(request: Request) -> list[dict[str, Any]]:
        state.refresh_devices()
        from phonectl.device_groups import load_store

        root, allowed = _groups_root(request)
        if config_store is not None:
            from phonectl.device_groups import normalize_store

            aliases = normalize_store(config_store.get_json("groups", _groups_shared_scope(request)))["aliases"]
        else:
            aliases = load_store(root)["aliases"]
        out = []
        for d in state.pool.list_devices():
            if allowed is not None and d.id not in allowed:
                continue
            row = d.model_dump()
            if aliases.get(d.id):
                row["alias"] = aliases[d.id]
            out.append(row)
        return out

    # ---- 录制器（租户独立实例，master 用 state.recorder）----
    _rec_lock = threading.Lock()
    _tenant_recorders: dict[str, Any] = {}
    _shared_recorders: dict[str, Any] = {}

    def _recorder_for(request: Request) -> Any:
        p = getattr(request.state, "principal", None)
        is_tenant = bool(p and p.get("kind") == "tenant" and tenant_store is not None)
        if record_store is not None:
            scope = f"tenant:{p['tenant']['id']}" if is_tenant else "master"
            with _rec_lock:
                rec = _shared_recorders.get(scope)
                if rec is None:
                    rec = record_store.session(scope)
                    _shared_recorders[scope] = rec
                return rec
        if is_tenant:
            tid = str(p["tenant"]["id"])
            with _rec_lock:
                rec = _tenant_recorders.get(tid)
                if rec is None:
                    from phonectl.flows.recorder import Recorder

                    rec = Recorder()
                    _tenant_recorders[tid] = rec
                return rec
        return state.recorder

    # ---- 设备别名 / 分组持久化（租户数据存放在 data_root/tenants/<tid>/ 相互隔离） ----
    @app.get("/groups", dependencies=[Depends(auth)])
    async def groups_list(request: Request) -> dict[str, Any]:
        from phonectl.device_groups import load_store

        root, allowed = _groups_root(request)
        if config_store is not None:
            from phonectl.device_groups import normalize_store

            store = normalize_store(config_store.get_json("groups", _groups_shared_scope(request)))
        else:
            store = load_store(root)
        groups = store["groups"]
        if allowed is not None:
            groups = {k: [d for d in v if d in allowed] for k, v in groups.items()}
        aliases = store["aliases"]
        if allowed is not None:
            aliases = {k: v for k, v in aliases.items() if k in allowed}
        return {"aliases": aliases, "groups": groups}

    @app.put("/devices/{device_id}/alias", dependencies=[Depends(auth)])
    async def device_alias_set(device_id: str, body: AliasIn, request: Request) -> dict[str, Any]:
        from phonectl.device_groups import GroupError, normalize_store, set_alias, with_alias

        root, _ = _groups_root(request)
        try:
            if config_store is not None:
                raw = config_store.get_json("groups", _groups_shared_scope(request))
                store = _groups_put_shared(request, with_alias(normalize_store(raw), device_id, body.alias))
            else:
                store = set_alias(root, device_id, body.alias)
        except GroupError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "device_id": device_id, "alias": store["aliases"].get(device_id, "")}

    @app.delete("/devices/{device_id}/alias", dependencies=[Depends(auth)])
    async def device_alias_delete(device_id: str, request: Request) -> dict[str, Any]:
        from phonectl.device_groups import normalize_store, set_alias, with_alias

        root, _ = _groups_root(request)
        if config_store is not None:
            raw = config_store.get_json("groups", _groups_shared_scope(request))
            store = _groups_put_shared(request, with_alias(normalize_store(raw), device_id, ""))
        else:
            store = set_alias(root, device_id, "")
        return {"ok": True, "device_id": device_id, "alias": store["aliases"].get(device_id, "")}

    @app.put("/groups/{name}", dependencies=[Depends(auth)])
    async def group_save(name: str, body: GroupSaveIn, request: Request) -> dict[str, Any]:
        from phonectl.device_groups import GroupError, normalize_store, set_group, with_group

        root, allowed = _groups_root(request)
        if allowed is not None and any(d not in allowed for d in body.device_ids):
            raise HTTPException(status_code=403, detail="device_forbidden")
        try:
            if config_store is not None:
                raw = config_store.get_json("groups", _groups_shared_scope(request))
                store = _groups_put_shared(request, with_group(normalize_store(raw), name, body.device_ids,
                                                               append=body.append))
            else:
                store = set_group(root, name, body.device_ids, append=body.append)
        except GroupError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "name": name, "device_ids": store["groups"].get(name, [])}

    @app.delete("/groups/{name}", dependencies=[Depends(auth)])
    async def group_delete(name: str, request: Request) -> dict[str, Any]:
        from phonectl.device_groups import GroupError, delete_group, normalize_store, without_group

        root, _ = _groups_root(request)
        try:
            if config_store is not None:
                raw = config_store.get_json("groups", _groups_shared_scope(request))
                store, ok = without_group(normalize_store(raw), name)
                if ok:
                    _groups_put_shared(request, store)
            else:
                ok = delete_group(root, name)
        except GroupError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not ok:
            raise HTTPException(status_code=404, detail="group_not_found")
        return {"ok": True, "name": name}

    @app.post("/devices/{device_id}/tap", dependencies=[Depends(auth)])
    async def tap(device_id: str, body: TapIn, request: Request) -> dict[str, Any]:
        rec = _recorder_for(request)
        if rec.active:
            if body.label:
                rec.record("tap", label=body.label)
            else:
                if body.norm:
                    w, h = await asyncio.to_thread(state.driver(device_id).screen_size, device_id)
                    px, py = body.x * w, body.y * h
                else:
                    px, py = body.x, body.y
                rec.record("tap", x=px, y=py)
        await asyncio.to_thread(state.tap_xy, device_id, body.x, body.y, body.norm)
        return {"ok": True}

    @app.post("/devices/{device_id}/tap-text", dependencies=[Depends(auth)])
    async def tap_text(device_id: str, body: TapTextIn, request: Request) -> dict[str, Any]:
        res = await asyncio.to_thread(state.tap_text, device_id, body.target, body.by)
        rec = _recorder_for(request)
        if rec.active:
            rec.record("tap", label=res.text or body.target)
        return res.model_dump()

    @app.get("/devices/{device_id}/guide", dependencies=[Depends(auth)])
    async def device_guide(device_id: str) -> dict[str, Any]:
        """iPhone WDA 修复引导：只读诊断（配置/最近任务/环境）+ 可执行步骤；不自动启动或重建。"""
        devs = {d.id: d for d in state.pool.list_devices()}
        dev = devs.get(device_id)
        if dev is None:
            raise HTTPException(status_code=404, detail=f"未知设备: {device_id}")
        from phonectl import wda_guide as _wg

        g = await asyncio.to_thread(_wg.diagnose, state.cfg, device_id=device_id)
        g["platform"] = dev.platform
        g["state"] = dev.state
        return g

    @app.post("/devices/{device_id}/repair", dependencies=[Depends(auth)])
    async def repair_device(device_id: str, rebuild: bool = False) -> dict[str, Any]:
        """修复设备（WDA 重启/重签）；锁屏解锁后点重试也走这里。iOS 失败时附带 guide（步骤+最近任务错误）。"""
        devs = {d.id: d for d in state.pool.list_devices()}
        if device_id not in devs:
            raise HTTPException(status_code=404, detail=f"未知设备: {device_id}")
        try:
            ok = await asyncio.to_thread(state.repair, device_id, rebuild=rebuild)
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if ok:
            await asyncio.to_thread(state.refresh_devices)
        out: dict[str, Any] = {"ok": ok, "device_id": device_id, "rebuild": rebuild}
        dev = devs.get(device_id)
        if dev is not None and getattr(dev, "platform", "") == "ios":
            from phonectl import wda_guide as _wg

            try:
                out["guide"] = await asyncio.to_thread(_wg.diagnose, state.cfg, device_id=device_id)
            except Exception:  # noqa: BLE001 - 引导失败不影响修复结果
                pass
        return out

    @app.post("/devices/{device_id}/swipe", dependencies=[Depends(auth)])
    async def swipe(device_id: str, body: SwipeIn, request: Request) -> dict[str, Any]:
        rec = _recorder_for(request)
        if rec.active:
            dx, dy = body.x2 - body.x1, body.y2 - body.y1
            if abs(dy) >= abs(dx):
                direction = "up" if dy < 0 else "down"
            else:
                direction = "left" if dx < 0 else "right"
            rec.record("swipe", direction=direction)
        await asyncio.to_thread(state.swipe, device_id, body.x1, body.y1, body.x2, body.y2,
                                 body.duration_ms, body.norm)
        return {"ok": True}

    @app.post("/devices/{device_id}/press", dependencies=[Depends(auth)])
    async def press_button(device_id: str, body: PressIn, request: Request) -> dict[str, Any]:
        rec = _recorder_for(request)
        if rec.active and body.button == "back":
            # flow schema 只有 back op（没有 home op），录制阶段只记 back
            rec.record("back")
        await asyncio.to_thread(state.press, device_id, body.button)
        return {"ok": True, "button": body.button}

    @app.post("/devices/{device_id}/type", dependencies=[Depends(auth)])
    async def type_text(device_id: str, body: TypeIn, request: Request) -> dict[str, Any]:
        rec = _recorder_for(request)
        if rec.active:
            rec.record("type", text=body.text, **({"submit": True} if body.submit else {}))
        if body.submit:
            await asyncio.to_thread(state.type_text, device_id, body.text, submit=True)
        else:
            await asyncio.to_thread(state.type_text, device_id, body.text)
        return {"ok": True, "submit": body.submit}

    @app.get("/devices/{device_id}/observe", dependencies=[Depends(auth)])
    async def observe(device_id: str, request: Request) -> dict[str, Any]:
        try:
            obs = await asyncio.to_thread(state.observe, device_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        rec = _recorder_for(request)
        if rec.active:
            rec.record("observe")
        return obs.model_dump()

    @app.get("/devices/{device_id}/screenshot", dependencies=[Depends(auth)])
    async def screenshot(device_id: str) -> Response:
        try:
            png = await asyncio.to_thread(state.screenshot, device_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        # 不同驱动返回格式不同（WDA 返回 JPEG，ADB/Agent/Web 返回 PNG），按魔数给正确 Content-Type
        if png[:2] == b"\xff\xd8":
            media = "image/jpeg"
        elif png[:8] == b"\x89PNG\r\n\x1a\n":
            media = "image/png"
        else:
            media = "application/octet-stream"
        return Response(content=png, media_type=media)

    @app.get("/devices/{device_id}/stream", dependencies=[Depends(auth)])
    async def stream(device_id: str) -> StreamingResponse:
        from phonectl.stream import get_pump

        try:
            state.driver(device_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        pump = get_pump(state, device_id)
        if pump.latest is None:
            # 先等首帧（有错立刻返回）→ 拿不到帧就别开 MJPEG（否则浏览器一直黑屏且不知道原因）
            pump.subscribe()
            try:
                first = await asyncio.to_thread(pump.wait_next, -1, 4.0)
            finally:
                pump.unsubscribe()
            if first is None:
                raise HTTPException(status_code=503, detail=pump.error or "设备暂无画面（可能锁屏或离线）")

        async def gen() -> Any:
            pump.subscribe()
            ver = -1
            try:
                while True:
                    frame = await asyncio.to_thread(pump.wait_next, ver, 5.0)
                    if frame is None:
                        if pump.closed:
                            break
                        continue
                    ver, jpeg = frame
                    yield (b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                           + str(len(jpeg)).encode() + b"\r\n\r\n" + jpeg + b"\r\n")
            finally:
                pump.unsubscribe()

        return StreamingResponse(gen(), media_type="multipart/x-mixed-replace; boundary=frame")

    @app.get("/debug/pumps", dependencies=[Depends(auth)])
    async def debug_pumps() -> dict[str, Any]:
        """流诊断：每个设备 FramePump 的间隔/实际帧数/版本/订阅数/最近错误。"""
        pumps = getattr(state, "_frame_pumps", {}) or {}
        return {did: {"interval": round(p.interval, 4), "frames": p.frames, "version": p.version,
                      "subs": p._subs, "latest_len": len(p.latest or b""), "error": p.error,
                      "closed": p.closed} for did, p in pumps.items()}

    @app.get("/debug/agents/stream", dependencies=[Depends(auth)])
    async def debug_agents_stream() -> dict[str, Any]:
        """Agent 二进制帧流诊断：H.264 解码器 seq/最近帧年龄/错误 + JPEG 直存帧。"""
        return state.agent_registry.debug_stream_state()  # type: ignore[attr-defined]

    def _flows_path(request: Request, flows: str | None) -> tuple[Path, bool]:
        """返回 (flows 文件路径, 是否租户)。租户固定使用 tenants/<tid>/flows.json，禁止自定义路径（防路径穿越/越权读写）。"""
        p = getattr(request.state, "principal", None)
        if p and p.get("kind") == "tenant" and tenant_store is not None:
            if flows:
                raise HTTPException(status_code=400, detail="租户不支持自定义 flows 路径")
            tid = str(p["tenant"]["id"])
            return state.cfg.data_root / "tenants" / tid / "flows.json", True
        return (state.flows_path(flows), False)

    def _flows_store_key(request: Request, flows: str | None = None) -> tuple[str, bool]:
        """集群模式 flows 在 ConfigStore 的 key（tenant:<tid> / path:<abs> / master）。"""
        p = getattr(request.state, "principal", None)
        if p and p.get("kind") == "tenant" and tenant_store is not None:
            if flows:
                raise HTTPException(status_code=400, detail="租户不支持自定义 flows 路径")
            return f"tenant:{p['tenant']['id']}", True
        if flows:
            return f"path:{Path(flows).expanduser()}", False
        return "master", False

    def _shared_flows(request: Request, flows: str | None = None) -> tuple[dict[str, Any], str, bool]:
        key, is_tenant = _flows_store_key(request, flows)
        raw = config_store.get_json("flows", key)
        if not isinstance(raw, dict):
            raw = {}
        return raw, key, is_tenant

    def _run_device_allowed(request: Request, run_id: str) -> None:
        p = getattr(request.state, "principal", None)
        if not (p and p.get("kind") == "tenant" and tenant_store is not None):
            return
        handle = state.runs.get(run_id)
        if handle is None:
            raise HTTPException(status_code=404, detail=f"unknown run: {run_id}")
        bound = set(tenant_store.list_tenant_devices(str(p["tenant"]["id"])))
        if str(getattr(handle, "device_id", "")) not in bound:
            raise HTTPException(status_code=403, detail="device_forbidden")

    @app.get("/flows", dependencies=[Depends(auth)])
    async def flows(request: Request, flows: str | None = None) -> dict[str, Any]:
        if config_store is not None:
            from phonectl.flows.schema import parse_flows_data

            raw, _key, _is_tenant = _shared_flows(request, flows)
            try:
                items = parse_flows_data(raw)
            except FlowError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return {"flows": [{"name": f.name, "description": f.description, "steps": len(f.steps)}
                              for f in items.values()]}
        path, is_tenant = _flows_path(request, flows)
        if is_tenant and not path.exists():
            return {"flows": []}
        try:
            items = state.load_flows(str(path) if is_tenant else flows)
        except FlowError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"flows": [{"name": f.name, "description": f.description, "steps": len(f.steps)}
                          for f in items.values()]}

    @app.get("/flows/{name}", dependencies=[Depends(auth)])
    async def flow_get(name: str, request: Request, flows: str | None = None) -> dict[str, Any]:
        if config_store is not None:
            raw, _key, is_tenant = _shared_flows(request, flows)
            if name not in raw:
                raise HTTPException(status_code=404, detail=f"flow not found: {name}")
            return {"name": name, "flow": raw[name], "path": ("tenant" if is_tenant else "shared")}
        path, is_tenant = _flows_path(request, flows)
        if not path.exists():
            raise HTTPException(status_code=404, detail=f"flows file not found: {path}")
        raw = json.loads(path.read_text(encoding="utf-8"))
        if name not in raw:
            raise HTTPException(status_code=404, detail=f"flow not found: {name}")
        return {"name": name, "flow": raw[name], "path": ("tenant" if is_tenant else str(path))}

    @app.post("/flows/validate", dependencies=[Depends(auth)])
    async def flow_validate(body: FlowValidateIn) -> dict[str, Any]:
        try:
            flow = parse_flow({"name": body.flow.get("name") or "draft", **body.flow})
        except FlowError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "name": flow.name, "steps": len(flow.steps)}

    @app.post("/flows/save", dependencies=[Depends(auth)])
    async def flow_save(body: FlowSaveIn, request: Request) -> dict[str, Any]:
        name = body.name or str(body.flow.get("name") or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail="missing flow name")
        data = {k: v for k, v in body.flow.items() if k != "name"}
        try:
            parse_flow({"name": name, **data})
        except FlowError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if config_store is not None:
            raw, key, is_tenant = _shared_flows(request, body.flows)
            raw[name] = data
            config_store.put_json("flows", key, raw)
            return {"ok": True, "name": name, "path": ("tenant" if is_tenant else "shared")}
        path, is_tenant = _flows_path(request, body.flows)
        raw: dict[str, Any] = {}
        if path.exists():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                raw = {}
        raw[name] = data
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"ok": True, "name": name, "path": ("tenant" if is_tenant else str(path))}

    # ---- 录制（租户录制器独立；租户录完写入租户 flows.json；名称白名单防路径穿越）----
    @app.post("/record/start", dependencies=[Depends(auth)])
    async def record_start(request: Request) -> dict[str, Any]:
        _recorder_for(request).start()
        return {"recording": True, "steps": []}

    @app.get("/record/status", dependencies=[Depends(auth)])
    async def record_status(request: Request) -> dict[str, Any]:
        rec = _recorder_for(request)
        return {"recording": rec.active, "steps": list(rec.steps)}

    @app.post("/record/stop", dependencies=[Depends(auth)])
    async def record_stop(body: RecordStopIn, request: Request) -> dict[str, Any]:
        import re as _re

        rec = _recorder_for(request)
        rec.stop()
        flow = rec.to_flow(body.name)
        name = str(flow.get("name") or "")
        if not _re.fullmatch(r"[A-Za-z0-9_\-\u4e00-\u9fff]{1,64}", name):
            raise HTTPException(status_code=400, detail="录制流程名不合法（1-64 位字母/数字/下划线/连字符/中文）")
        if not flow.get("steps"):
            raise HTTPException(status_code=400, detail="没有录到任何步骤（先确认设备已解锁并有操作）")
        payload = {name: {"description": flow.get("description", "录制生成"),
                          "steps": flow.get("steps", [])}}
        try:
            parse_flow({"name": name, **payload[name]})
        except FlowError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if config_store is not None:
            key, is_tenant = _flows_store_key(request, None)
            raw, _key, _t = _shared_flows(request, None)
            raw[name] = payload[name]
            config_store.put_json("flows", key, raw)
            if not is_tenant:
                config_store.put_json("profiles", f"{name}.json", payload)
            return {"flow": flow, "path": ("tenant" if is_tenant else "shared")}
        path, is_tenant = _flows_path(request, None)
        if is_tenant:
            raw: dict[str, Any] = {}
            if path.exists():
                try:
                    raw = json.loads(path.read_text(encoding="utf-8"))
                except Exception:  # noqa: BLE001
                    raw = {}
            raw[name] = payload[name]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
            return {"flow": flow, "path": "tenant"}
        path = state.cfg.profiles_dir / f"{name}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"flow": flow, "path": str(path)}

    @app.post("/flows/{name}/run", dependencies=[Depends(auth)])
    async def run_flow(name: str, body: RunIn, request: Request) -> dict[str, Any]:
        path, is_tenant = _flows_path(request, body.flows)
        p = getattr(request.state, "principal", None)
        if p and p.get("kind") == "tenant" and tenant_store is not None:
            bound = set(tenant_store.list_tenant_devices(str(p["tenant"]["id"])))
            try:
                did = state.device_id(body.device_id)
            except RuntimeError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            if did not in bound:
                raise HTTPException(status_code=403, detail="device_forbidden")
            body = RunIn(device_id=did, vars=body.vars, flows=None)
        lease = _quota_acquire(request)
        flows_data: dict[str, Any] | None = None
        run_flows: str | None = str(path) if is_tenant else body.flows
        if config_store is not None:
            flows_data, _key, _is_tenant = _shared_flows(request, body.flows)
            run_flows = None
        try:
            handle = state.start_run(name, body.device_id, body.vars,
                                     flows=run_flows, flows_data=flows_data)
        except (FlowError, RuntimeError) as exc:
            _quota_release(lease)
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception:
            _quota_release(lease)
            raise
        _quota_watch(lease, handle.done)
        return handle.snapshot()

    @app.get("/runs/{run_id}", dependencies=[Depends(auth)])
    async def run_status(run_id: str, request: Request) -> dict[str, Any]:
        _run_device_allowed(request, run_id)
        try:
            return state.run_status(run_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/runs/{run_id}/events", dependencies=[Depends(auth)])
    async def run_events(run_id: str, request: Request) -> EventSourceResponse:
        _run_device_allowed(request, run_id)
        handle = state.runs.get(run_id)
        if handle is None:
            if run_bus is None or presence is None:
                raise HTTPException(status_code=404, detail="unknown_run")
            owner = await asyncio.to_thread(presence.run_owner, run_id)
            if owner is None or not owner.get("online", True):
                raise HTTPException(status_code=404, detail="unknown_run")
            p = getattr(request.state, "principal", None)
            if p and p.get("kind") == "tenant" and tenant_store is not None:
                bound = set(tenant_store.list_tenant_devices(str(p["tenant"]["id"])))
                if str(owner.get("device_id") or "") not in bound:
                    raise HTTPException(status_code=403, detail="device_forbidden")

            async def gen_bus() -> Any:
                async for ev in run_bus.subscribe(run_id, from_seq=0):
                    yield {"event": ev.get("type", "message"), "data": json.dumps(ev, ensure_ascii=False)}

            return EventSourceResponse(gen_bus())

        async def gen() -> Any:
            async for ev in iter_events(handle):
                yield {"event": ev.get("type", "message"), "data": json.dumps(ev, ensure_ascii=False)}

        return EventSourceResponse(gen())

    @app.get("/runs/{run_id}/report.md", dependencies=[Depends(auth)])
    async def run_report(run_id: str, request: Request) -> PlainTextResponse:
        _run_device_allowed(request, run_id)
        path = state.cfg.runs_dir / run_id / "report.md"
        if not path.exists():
            raise HTTPException(status_code=404, detail="report_not_found")
        return PlainTextResponse(path.read_text(encoding="utf-8"), media_type="text/markdown")

    def _group_targets(group: str, device_ids: list[str], request: Request) -> list[str]:
        """device_ids 优先；否则查持久化分组（租户使用独立目录与设备归属校验）；都没有返回空列表。"""
        p = getattr(request.state, "principal", None)
        bound: set[str] | None = None
        root = state.cfg.data_root
        if p and p.get("kind") == "tenant" and tenant_store is not None:
            tid = str(p["tenant"]["id"])
            bound = set(tenant_store.list_tenant_devices(tid))
            root = state.cfg.data_root / "tenants" / tid
        if device_ids:
            if bound is not None and any(d not in bound for d in device_ids):
                raise HTTPException(status_code=403, detail="device_forbidden")
            return list(device_ids)
        from phonectl.device_groups import normalize_store

        if config_store is not None:
            tid = None
            if p and p.get("kind") == "tenant" and tenant_store is not None:
                tid = str(p["tenant"]["id"])
            scope = f"tenant:{tid}" if tid else "master"
            gstore = normalize_store(config_store.get_json("groups", scope))
            members = gstore["groups"].get(group)
            if members is None:
                return []
            if bound is not None:
                members = [m for m in members if m in bound]
            return list(members)
        from phonectl.device_groups import group_members

        members = group_members(root, group)
        if members is None:
            return []
        if bound is not None:
            members = [m for m in members if m in bound]
        return list(members)

    @app.post("/groups/{group}/actions", dependencies=[Depends(auth)])
    async def group_action(group: str, body: GroupActionIn, request: Request) -> dict[str, Any]:
        targets = _group_targets(group, body.device_ids, request)
        if not targets:
            raise HTTPException(status_code=400, detail="没有目标设备（传入 device_ids 或先保存分组）")
        lease = _quota_acquire(request)
        try:
            out = await asyncio.to_thread(
                state.broadcast_action, targets, body.action, body.params,
                jitter_ms=body.jitter_ms, max_workers=body.max_workers,
            )
        except (ValueError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            _quota_release(lease)
        out["group"] = group
        return out

    @app.post("/groups/{group}/run", dependencies=[Depends(auth)])
    async def group_run(group: str, body: GroupRunIn, request: Request) -> dict[str, Any]:
        targets = _group_targets(group, body.device_ids, request)
        if not targets:
            raise HTTPException(status_code=400, detail="没有目标设备（传入 device_ids 或先保存分组）")
        path, is_tenant = _flows_path(request, body.flows)
        lease = _quota_acquire(request)
        flows_data: dict[str, Any] | None = None
        b_flows: str | None = str(path) if is_tenant else body.flows
        if config_store is not None:
            flows_data, _key, _t = _shared_flows(request, body.flows)
            b_flows = None
        try:
            return await asyncio.to_thread(
                state.broadcast, group, targets, body.flow, body.vars,
                flows=b_flows, jitter_ms=body.jitter_ms, max_workers=body.max_workers,
                flows_data=flows_data,
            )
        except (FlowError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            _quota_release(lease)

    @app.post("/runs/diff", dependencies=[Depends(auth)])
    async def runs_diff(body: DiffIn) -> dict[str, Any]:
        def resolve(p: str) -> Path:
            cand = state.cfg.runs_dir / p
            return cand if cand.exists() else Path(p).expanduser()

        try:
            result = diff_paths(resolve(body.a), resolve(body.b))
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        result["markdown"] = render_diff_markdown(result)
        return result

    @app.post("/api/chat", dependencies=[Depends(auth)])
    async def api_chat(body: ChatIn, request: Request) -> EventSourceResponse:
        """自然语言目标 → Agent 工具循环（SSE：assistant / tool / answer / done）。"""
        from phonectl.ai.agent import PROMPT_TEMPLATES, run_agent
        from phonectl.ai.llm import LlmClient, LlmConfig
        from phonectl.ai.selectors import SelectorError, resolve_devices

        principal = getattr(request.state, "principal", None)
        tenant_allowed: set[str] | None = None
        if principal and principal.get("kind") == "tenant" and tenant_store is not None:
            tenant_allowed = set(tenant_store.list_tenant_devices(principal["tenant"]["id"]))
        try:
            did = state.device_id(body.device_id)
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if body.device_id and body.device_id not in {d.id for d in state.pool.list_devices()}:
            raise HTTPException(status_code=404, detail=f"未知设备: {body.device_id}")
        if tenant_allowed is not None and did not in tenant_allowed:
            raise HTTPException(status_code=403, detail="device_forbidden")
        goal = (body.goal or "").strip()
        if body.template:
            if body.template not in PROMPT_TEMPLATES:
                raise HTTPException(status_code=400, detail=f"未知模板: {body.template}（可用: {sorted(PROMPT_TEMPLATES)}）")
            if not goal:
                goal = PROMPT_TEMPLATES[body.template]
        if not goal:
            raise HTTPException(status_code=400, detail="需要 goal 或 template")
        try:
            target_ids = resolve_devices(state, body.devices, default_ids=[did], max_devices=body.max_devices)
        except SelectorError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if tenant_allowed is not None:
            extra = [d for d in target_ids if d not in tenant_allowed]
            if extra:
                raise HTTPException(status_code=403, detail="device_forbidden")
        lease = _quota_acquire(request)
        loop = asyncio.get_running_loop()
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

        def on_event(ev: dict[str, Any]) -> None:
            loop.call_soon_threadsafe(q.put_nowait, ev)

        def worker() -> None:
            try:
                try:
                    client = app.state.llm
                    if client is None:
                        client = LlmClient(LlmConfig.from_env())
                    res = run_agent(state, target_ids[0], goal, client, max_steps=body.max_steps,
                                    on_event=on_event, targets=target_ids, dry_run=body.dry_run,
                                    max_devices=body.max_devices, max_tokens=body.max_tokens)
                    done = {"type": "done", "ok": res.get("ok"), "answer": res.get("answer"),
                            "reason": res.get("reason"), "run_id": res.get("run_id"),
                            "report": res.get("report"), "steps": res.get("steps"),
                            "devices": res.get("devices"), "dry_run": res.get("dry_run"),
                            "tokens_used": res.get("tokens_used")}
                except Exception as exc:  # noqa: BLE001
                    done = {"type": "done", "ok": False, "reason": f"{type(exc).__name__}: {exc}"}
            finally:
                _quota_release(lease)
            loop.call_soon_threadsafe(q.put_nowait, done)

        threading.Thread(target=worker, daemon=True, name="ai-chat").start()

        async def gen() -> Any:
            while True:
                ev = await q.get()
                yield {"event": str(ev.get("type") or "message"),
                       "data": json.dumps(ev, ensure_ascii=False)}
                if ev.get("type") == "done":
                    break

        return EventSourceResponse(gen())

    # ---- H5 UI 模板（设计器）：租户隔离到 data_root/tenants/<tid>/ui_templates（集群模式走 ConfigStore）----
    def _ui_templates_root(request: Request) -> Path:
        p = getattr(request.state, "principal", None)
        if p and p.get("kind") == "tenant" and tenant_store is not None:
            return state.cfg.data_root / "tenants" / str(p["tenant"]["id"])
        return state.cfg.data_root

    def _ui_scope(request: Request) -> str:
        p = getattr(request.state, "principal", None)
        if p and p.get("kind") == "tenant" and tenant_store is not None:
            return f"tenant:{p['tenant']['id']}"
        return "master"

    @app.get("/ui-templates", dependencies=[Depends(auth)])
    async def ui_templates_list(request: Request) -> dict[str, Any]:
        if config_store is not None:
            scope = _ui_scope(request)
            out: list[dict[str, Any]] = []
            for path in config_store.list_prefix("ui_templates", f"{scope}/"):
                raw = config_store.get_json("ui_templates", path) or {}
                if isinstance(raw, dict):
                    tid = path.rsplit("/", 1)[-1]
                    out.append({"id": raw.get("id") or tid, "name": raw.get("name") or tid,
                                "width": raw.get("width", 720), "height": raw.get("height", 480),
                                "updated_at": raw.get("updated_at", 0)})
            out.sort(key=lambda x: x.get("updated_at", 0), reverse=True)
            return {"templates": out}
        from phonectl.ui_templates import list_templates

        return {"templates": list_templates(_ui_templates_root(request))}

    @app.get("/ui-templates/{tid}", dependencies=[Depends(auth)])
    async def ui_templates_get(tid: str, request: Request) -> dict[str, Any]:
        from dataclasses import asdict

        from phonectl.ui_templates import UiTemplateError, load_template, validate_id

        if config_store is not None:
            try:
                validate_id(tid)
            except UiTemplateError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            raw = config_store.get_json("ui_templates", f"{_ui_scope(request)}/{tid}")
            if not isinstance(raw, dict):
                raise HTTPException(status_code=404, detail="template_not_found")
            return raw
        try:
            tpl = load_template(_ui_templates_root(request), tid)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="template_not_found") from exc
        except UiTemplateError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return asdict(tpl)

    @app.post("/ui-templates", dependencies=[Depends(auth)])
    async def ui_templates_save(body: UiTemplateIn, request: Request) -> dict[str, Any]:
        from dataclasses import asdict

        from phonectl.ui_templates import UiTemplate, UiTemplateError, save_template, validate_id

        tid = body.id or ("tpl-" + uuid.uuid4().hex[:8])
        if config_store is not None:
            try:
                validate_id(tid)
            except UiTemplateError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            tpl = UiTemplate(id=tid, name=body.name, html=body.html, css=body.css, js=body.js,
                             width=body.width, height=body.height)
            data = asdict(tpl)
            config_store.put_json("ui_templates", f"{_ui_scope(request)}/{tid}", data)
            return data
        try:
            tpl = save_template(_ui_templates_root(request), UiTemplate(
                id=tid, name=body.name, html=body.html, css=body.css, js=body.js,
                width=body.width, height=body.height))
        except UiTemplateError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return asdict(tpl)

    @app.delete("/ui-templates/{tid}", dependencies=[Depends(auth)])
    async def ui_templates_delete(tid: str, request: Request) -> dict[str, Any]:
        if config_store is not None:
            from phonectl.ui_templates import UiTemplateError, validate_id

            try:
                validate_id(tid)
            except UiTemplateError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            ok = config_store.delete("ui_templates", f"{_ui_scope(request)}/{tid}")
        else:
            from phonectl.ui_templates import UiTemplateError, delete_template

            try:
                ok = delete_template(_ui_templates_root(request), tid)
            except UiTemplateError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not ok:
            raise HTTPException(status_code=404, detail="template_not_found")
        return {"ok": True, "id": tid}

    # ---- 定时任务（flow / ai）：管理持久化记录；租户任务按 tenant-<tid>- 前缀命名空间隔离 ----
    def _sched_db() -> Any:
        return state.cfg.data_root / "schedules.db"

    def _tenant_scope(request: Request) -> tuple[str | None, set[str]]:
        p = getattr(request.state, "principal", None)
        if p and p.get("kind") == "tenant" and tenant_store is not None:
            tid = str(p["tenant"]["id"])
            return tid, set(tenant_store.list_tenant_devices(tid))
        return None, set()

    def _sched_name(name: str, tid: str | None) -> str:
        return f"tenant-{tid}-{name}" if tid else name

    def _sched_view(rec: dict[str, Any], tid: str | None) -> dict[str, Any]:
        if tid and str(rec.get("name") or "").startswith(f"tenant-{tid}-"):
            rec = dict(rec)
            rec["name"] = rec["name"][len(f"tenant-{tid}-"):]
        return rec

    def _tenant_sched_devices(devices: Any, bound: set[str]) -> dict[str, Any]:
        if devices is None or devices == "all":
            ids = [d for d in sorted(bound)]
        elif isinstance(devices, str):
            if devices.startswith("group:"):
                raise HTTPException(status_code=400, detail="租户定时任务不支持 group: 选择器")
            ids = [x.strip() for x in devices.split(",") if x.strip()]
        elif isinstance(devices, dict):
            mode = devices.get("mode")
            if mode == "ids":
                ids = [str(x) for x in (devices.get("device_ids") or [])]
            elif mode == "single":
                ids = [str(devices.get("device_id") or "")] if devices.get("device_id") else []
            else:
                raise HTTPException(status_code=400, detail="租户定时任务仅支持 all / ids / single 设备选择器")
        else:
            raise HTTPException(status_code=400, detail="devices 选择器不合法")
        ids = list(dict.fromkeys(i for i in ids if i))
        if not ids:
            raise HTTPException(status_code=400, detail="租户无可用设备")
        if any(i not in bound for i in ids):
            raise HTTPException(status_code=403, detail="device_forbidden")
        return {"mode": "ids", "device_ids": ids}

    @app.get("/schedules", dependencies=[Depends(auth)])
    async def schedules_list(request: Request) -> dict[str, Any]:
        from phonectl.scheduler.store import ScheduleStore

        tid, _ = _tenant_scope(request)
        store = ScheduleStore(_sched_db())
        try:
            rows = store.list()
        finally:
            store.close()
        if tid:
            prefix = f"tenant-{tid}-"
            rows = [_sched_view(r, tid) for r in rows if str(r.get("name") or "").startswith(prefix)]
        return {"schedules": rows}

    @app.post("/schedules", dependencies=[Depends(auth)])
    async def schedules_save(body: ScheduleIn, request: Request) -> dict[str, Any]:
        import re

        from phonectl.scheduler.jobs import ScheduleError, SchedulerService

        if not re.fullmatch(r"[A-Za-z0-9_\-\u4e00-\u9fff]{1,64}", body.name):
            raise HTTPException(status_code=400, detail="任务名不合法（1-64 位字母/数字/下划线/连字符/中文）")
        tid, bound = _tenant_scope(request)
        name = _sched_name(body.name, tid)
        svc = SchedulerService(_sched_db(), fire=lambda rec: None)
        try:
            if body.kind == "ai":
                devices = _tenant_sched_devices(body.devices, bound) if tid else body.devices
                rec = svc.add_ai(
                    name, body.goal, template=body.template, devices=devices,
                    dry_run=body.dry_run, max_steps=body.max_steps, max_tokens=body.max_tokens,
                    max_devices=body.max_devices, cron=body.cron, interval=body.interval)
            elif body.kind == "flow":
                if not (body.flow or "").strip():
                    raise ScheduleError("flow 任务需要 flow 名称")
                sched_flows = body.flows
                if tid:
                    if not body.device_id:
                        raise HTTPException(status_code=400, detail="租户流程定时任务需要 device_id")
                    if body.device_id not in bound:
                        raise HTTPException(status_code=403, detail="device_forbidden")
                    if body.flows:
                        raise HTTPException(status_code=400, detail="租户不支持自定义 flows 路径")
                if config_store is not None:
                    key, _is_t = _flows_store_key(request, body.flows)
                    sched_flows = f"cfg:{key}"
                    body = ScheduleIn(**{**body.model_dump(), "flows": None})
                elif tid:
                    sched_flows = str(_flows_path(request, None)[0])
                    body = ScheduleIn(**{**body.model_dump(), "flows": sched_flows})
                rec = svc.add(
                    name, body.flow or "", device_id=body.device_id, cron=body.cron,
                    interval=body.interval, flows=sched_flows, variables=body.variables)
            else:
                raise ScheduleError(f"未知 kind: {body.kind}（flow 或 ai）")
            return {"ok": True, "schedule": _sched_view(rec, tid)}
        except ScheduleError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            svc.shutdown()

    @app.delete("/schedules/{name}", dependencies=[Depends(auth)])
    async def schedules_delete(name: str, request: Request) -> dict[str, Any]:
        from phonectl.scheduler.store import ScheduleStore

        tid, _ = _tenant_scope(request)
        stored = _sched_name(name, tid)
        store = ScheduleStore(_sched_db())
        try:
            if not store.delete(stored):
                raise HTTPException(status_code=404, detail="schedule_not_found")
            return {"ok": True, "name": name}
        finally:
            store.close()

    @app.post("/schedules/{name}/run", dependencies=[Depends(auth)])
    async def schedules_run_now(name: str, request: Request) -> dict[str, Any]:
        from phonectl.scheduler.ai_task import fire_schedule
        from phonectl.scheduler.store import ScheduleStore

        tid, _ = _tenant_scope(request)
        stored = _sched_name(name, tid)
        store = ScheduleStore(_sched_db())
        try:
            rec = store.get(stored)
            if rec is None:
                raise HTTPException(status_code=404, detail="schedule_not_found")
        finally:
            store.close()
        lease = _quota_acquire(request)
        try:
            res = fire_schedule(state.cfg, rec, ai_state=state, ai_client=llm,
                                tenant_store=tenant_store, skip_lease=True)
        except Exception as exc:  # noqa: BLE001
            msg = f"{type(exc).__name__}: {exc}"
            store = ScheduleStore(_sched_db())
            try:
                store.record_run(stored, run_id=None, ok=False, error=msg)
            finally:
                store.close()
            raise HTTPException(status_code=400, detail=msg) from exc
        finally:
            _quota_release(lease)
        run_id = getattr(res, "run_id", None)
        ok = bool(getattr(res, "ok", False))
        error = getattr(res, "error", None)
        store = ScheduleStore(_sched_db())
        try:
            store.record_run(stored, run_id=run_id, ok=ok, error=error)
            updated = store.get(stored)
        finally:
            store.close()
        return {"ok": ok, "run_id": run_id, "error": error,
                "schedule": _sched_view(updated, tid) if updated else updated}

    @app.get("/", response_class=HTMLResponse)
    async def index() -> HTMLResponse:
        p = WEB_DIR / "index.html"
        if not p.exists():
            return HTMLResponse("<h1>phone-ctl</h1><p>web/index.html 未生成</p>")
        # 设备墙是本地贴盘热改的前端：HTML 不缓存；资源 URL 上的 ?v= 自动换成当前 rev，
        # 这样即使浏览器里还留着旧版无 cache 头的 CSS/JS（启发式缓存），换 rev 也强制拉新文件
        html = re.sub(r"\?v=[0-9A-Za-z._-]+", f"?v={_web_rev()}", p.read_text(encoding="utf-8"))
        return HTMLResponse(html, headers={"Cache-Control": "no-store"})

    @app.get("/agent/entry", dependencies=[Depends(auth)])
    async def agent_entry() -> RedirectResponse:
        """跳到 Agent 会话页（DeepSeek Harness Web）：读取 scripts/agent-web.sh 写入的带 token 入口 URL。"""
        p = state.cfg.data_root / "chat" / "agent-url.txt"
        try:
            url = p.read_text(encoding="utf-8").strip()
        except OSError:
            url = ""
        if not url.startswith(("http://", "https://")):
            raise HTTPException(status_code=503, detail="agent_web_not_running：请先运行 scripts/agent-web.sh")
        return RedirectResponse(url, status_code=302)

    @app.get("/designer", response_class=HTMLResponse)
    async def designer() -> HTMLResponse:
        p = WEB_DIR / "designer.html"
        if not p.exists():
            return HTMLResponse("<h1>phone-ctl · UI 设计器</h1><p>web/designer.html 未生成</p>")
        html = re.sub(r"\?v=[0-9A-Za-z._-]+", f"?v={_web_rev()}", p.read_text(encoding="utf-8"))
        return HTMLResponse(html, headers={"Cache-Control": "no-store"})

    def _web_rev() -> str:
        """前端资源版本号：index.html + js/*.js + css/*.css 的 mtime/size 摘要（热更新与缓存失效用）。"""
        h = hashlib.sha1()
        files = [WEB_DIR / "index.html"]
        for sub in ("js", "css"):
            files.extend(sorted((WEB_DIR / sub).glob("*.*")))
        for fp in files:
            try:
                st = fp.stat()
                h.update(fp.name.encode())
                h.update(str(int(st.st_mtime_ns)).encode())
                h.update(str(st.st_size).encode())
            except OSError:
                continue
        return h.hexdigest()[:16]

    @app.get("/web/rev")
    async def web_rev() -> dict[str, Any]:
        return {"rev": _web_rev()}

    @app.get("/web/{path:path}")
    async def web_asset(path: str) -> FileResponse:
        base = WEB_DIR.resolve()
        p = (base / path).resolve()
        if not str(p).startswith(str(base) + os.sep) or not p.is_file():
            raise HTTPException(status_code=404, detail="asset_not_found")
        # no-cache = 每次带 ETag/Last-Modified 回源校验（未变 304），改 JS/CSS 不必手动清缓存
        if p.parent == (WEB_DIR / "js") and p.suffix == ".js":
            # ES module 的相对 import 解析不含 main.js 的 ?v=，这里给每个 './x.js' 也带上 rev，
            # 否则旧 HTML/旧 module 缓存会残留（曾出现新 HTML + 旧 CSS/JS 导致「? 操作说明」点了没反应）
            text = p.read_text(encoding="utf-8")
            text = re.sub(r"(\./[\w-]+\.js)(['\"])", lambda m: f"{m.group(1)}?v={_web_rev()}{m.group(2)}", text)
            return Response(content=text, media_type="application/javascript",
                            headers={"Cache-Control": "no-cache"})
        return FileResponse(p, headers={"Cache-Control": "no-cache"})

    return app
