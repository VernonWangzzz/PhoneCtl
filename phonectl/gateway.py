"""控制面 sticky 网关（多副本前置代理，2026-12-23）。

解决什么：控制面的设备/Agent 会话/SSE/内存 AppState 在**进程内**，多副本时需要把同一 Agent 的 WS
和它名下设备的 REST 请求固定路由到同一个上游副本（sticky），而不是随机负载均衡。

实现要点：
- 路由键：`X-Sticky-Key` 头 / `sticky_key` query 优先；否则 `/devices/{id}` → `device:{id}`、
  `/agents/{id}` → `agent:{id}`、`agent_id`/`agent` query → `agent:{id}`；其余按 `path:{path}`。
- Agent WS：先接收客户端第一帧（hello JSON），解析 `agent_id` 和 `devices` 记录映射，再选择上游并转发
  hello；同一 agent_id 重连固定回同副本（映射在网关内存；重启/多网关共享未做）。
- 上游健康：周期 GET `<upstream>/health`（默认 5s，超时 1s），不健康不参与路由；若设备/Agent 映射到的
  上游不健康 → 该 sticky 请求返回 502（不漂移到别的副本，避免打到不认识设备的副本）。
- HTTP：流式透传（SSE/MJPEG 可用），保留请求/响应头（过滤 hop-by-hop 与 content-length），透传 token 鉴权。
- 限制（如实）：映射表是**单网关进程内存**（多网关/重启后需重建，未接 Redis）；只解决路由，不复制
  AppState/队列会话（无状态化/Postgres 尚未落地）；非 sticky 路径按 path 哈希，语义上仍依赖单副本状态。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import JSONResponse, StreamingResponse

_HOP = {
    "host", "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailer", "transfer-encoding", "upgrade", "content-length",
}
_DEV_PATH = re.compile(r"^devices/([^/]+)")
_AGENT_PATH = re.compile(r"^agents/([^/]+)")
_RUN_PATH = re.compile(r"^runs/([^/]+)")


def hrw_pick(key: str, candidates: list[str]) -> str:
    """Rendezvous (HRW) 哈希：同一 key 稳定选同一上游；移除某上游只重映射原本属于它的 key。"""
    best = None
    best_score = -1
    for u in candidates:
        score = int.from_bytes(hashlib.sha256(f"{key}|{u}".encode("utf-8")).digest()[:8], "big")
        if score > best_score:
            best_score = score
            best = u
    assert best is not None
    return best


class HealthTracker:
    def __init__(self, upstreams: list[str], *, timeout: float = 1.0, interval: float = 5.0):
        self.upstreams = list(upstreams)
        self.timeout = float(timeout)
        self.interval = float(interval)
        self.status: dict[str, dict[str, Any]] = {
            u: {"healthy": False, "last_check": 0.0, "error": "not_checked", "latency_ms": None}
            for u in self.upstreams
        }
        self.client: httpx.AsyncClient | None = None
        self._lock = asyncio.Lock()
        self._tasks: dict[str, asyncio.Task[Any]] = {}

    def set_client(self, client: httpx.AsyncClient) -> None:
        self.client = client

    async def refresh(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and all(now - s["last_check"] < self.interval and s["last_check"] > 0
                             for s in self.status.values()):
            return
        async with self._lock:
            now = time.monotonic()
            if not force and all(now - s["last_check"] < self.interval and s["last_check"] > 0
                                 for s in self.status.values()):
                return
            for u in self.upstreams:
                old = self._tasks.get(u)
                if old is not None and not old.done():
                    continue
                self._tasks[u] = asyncio.create_task(self._probe_one(u))
            if self._tasks:
                await asyncio.gather(*list(self._tasks.values()), return_exceptions=True)

    async def _probe_one(self, u: str) -> None:
        t0 = time.monotonic()
        err = ""
        healthy = False
        try:
            assert self.client is not None
            r = await self.client.get(f"{u}/health", timeout=self.timeout)
            healthy = r.status_code == 200
            if not healthy:
                err = f"http_{r.status_code}"
        except Exception as exc:  # noqa: BLE001
            err = f"{type(exc).__name__}: {exc}"[:160]
        self.status[u] = {
            "healthy": healthy,
            "last_check": time.monotonic(),
            "error": err,
            "latency_ms": int((time.monotonic() - t0) * 1000),
        }

    def mark_unhealthy(self, u: str, error: str) -> None:
        if u in self.status:
            self.status[u] = {"healthy": False, "last_check": time.monotonic(),
                              "error": error[:160], "latency_ms": None}

    def healthy_upstreams(self) -> list[str]:
        return [u for u in self.upstreams if self.status.get(u, {}).get("healthy")]


class RedisRouteStore:
    """多网关共享路由表（键 phonectl:gw:route:<key>，值 JSON {upstream, ts}，TTL 秒级自动过期）。"""

    def __init__(self, client: "RedisClient", *, ttl: float = 60.0, prefix: str = "phonectl:gw:route:"):
        self.client = client
        self.ttl = max(1.0, float(ttl))
        self.prefix = prefix

    def get(self, key: str) -> str | None:
        from phonectl.coord import RedisError

        try:
            raw = self.client.get(self.prefix + key)
        except RedisError:
            return None
        if not raw:
            return None
        try:
            data = json.loads(raw)
            return str(data.get("upstream") or "") or None
        except Exception:  # noqa: BLE001
            return None

    def learn(self, key: str, upstream: str) -> None:
        from phonectl.coord import RedisError

        try:
            self.client.set(self.prefix + key,
                            json.dumps({"upstream": upstream, "ts": time.time()}, ensure_ascii=False),
                            px=int(self.ttl * 1000))
        except RedisError:
            pass


def create_gateway_app(upstreams: list[str], *, health_interval: float = 5.0,
                       health_timeout: float = 1.0, request_timeout: float = 60.0,
                       redis_url: str | None = None, route_ttl: float = 60.0,
                       route_refresh: float = 15.0) -> FastAPI:
    ups = [str(u).strip().rstrip("/") for u in upstreams if str(u).strip()]
    for u in ups:
        if not (u.startswith("http://") or u.startswith("https://")):
            raise ValueError(f"upstream 必须是 http(s):// 开头: {u!r}")

    health = HealthTracker(ups, timeout=health_timeout, interval=health_interval)
    routes: dict[str, str] = {}
    route_store: RedisRouteStore | None = None
    if redis_url:
        from phonectl.coord import RedisClient, RedisError

        try:
            route_store = RedisRouteStore(RedisClient.from_url(redis_url, timeout=2.0), ttl=route_ttl)
        except RedisError as exc:
            raise ValueError(f"gateway Redis 配置错误: {exc}") from exc

    def _lookup(key: str) -> str | None:
        if route_store is not None:
            # Redis 模式下以共享路由表为准：本地 routes 仅供 /gateway/health 展示，
            # 不再回退（否则进程内缓存永不过期，会一直指向已下线 owner）。
            return route_store.get(key)
        return routes.get(key)

    def _learn(key: str, upstream: str) -> None:
        routes[key] = upstream
        if route_store is not None:
            route_store.learn(key, upstream)

    @asynccontextmanager
    async def lifespan(app: FastAPI):  # type: ignore[no-untyped-def]
        client = httpx.AsyncClient(timeout=httpx.Timeout(request_timeout, connect=min(5.0, request_timeout)),
                                   follow_redirects=False)
        health.set_client(client)
        app.state.http_client = client

        async def _loop() -> None:
            while True:
                try:
                    await health.refresh(force=True)
                except Exception:  # noqa: BLE001
                    pass
                await asyncio.sleep(health.interval)

        task = asyncio.create_task(_loop())
        try:
            yield
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001
                pass
            await client.aclose()

    app = FastAPI(title="phone-ctl-gateway", lifespan=lifespan)
    app.state.health = health
    app.state.routes = routes

    def _pick(key: str, upstream: str | None = None) -> tuple[str | None, str]:
        healthy = health.healthy_upstreams()
        if upstream is not None:
            if upstream in healthy:
                return upstream, "sticky_route"
            return None, "sticky_upstream_unhealthy"
        if not healthy:
            return None, "no_healthy_upstream"
        return hrw_pick(key, healthy), "hash"

    def _chat_single_device(payload: Any) -> str | None:
        """从 /api/chat JSON body 中提取「单一设备」：device_id 或单设备 devices 选择器。"""
        if not isinstance(payload, dict):
            return None
        did = payload.get("device_id")
        if did:
            return str(did).strip() or None
        sel = payload.get("devices")
        if isinstance(sel, str):
            st = sel.strip()
            if not st or st in ("all", "default") or st.startswith("group:") or "," in st:
                return None
            if st.startswith("id:"):
                st = st.split(":", 1)[1].strip()
            return st or None
        if isinstance(sel, dict):
            mode = str(sel.get("mode") or "").strip().lower()
            if not mode and sel.get("device_id"):
                mode = "single"
            if mode == "single":
                return str(sel.get("device_id") or "").strip() or None
            if mode == "ids":
                raw = sel.get("device_ids") or []
                if isinstance(raw, str):
                    raw = [x.strip() for x in raw.split(",") if x.strip()]
                if isinstance(raw, list) and len(raw) == 1:
                    return str(raw[0]).strip() or None
        return None

    def _http_key(path: str, request: Request, body: bytes | None = None) -> tuple[str | None, str]:
        """返回 (mapped_upstream or None, sticky_key)。"""
        sk = request.headers.get("x-sticky-key") or request.query_params.get("sticky_key")
        if sk:
            sk = str(sk)
            if sk.startswith(("agent:", "device:")):
                return _lookup(sk), sk
            return None, sk
        m = _DEV_PATH.match(path)
        if m:
            key = f"device:{m.group(1)}"
            return _lookup(key), key
        m = _AGENT_PATH.match(path)
        if m:
            key = f"agent:{m.group(1)}"
            return _lookup(key), key
        m = _RUN_PATH.match(path)
        if m:
            key = f"run:{m.group(1)}"
            return _lookup(key), key
        if path == "api/chat":
            did = request.headers.get("x-device-id") or request.query_params.get("device_id")
            if not did and body:
                try:
                    payload = json.loads(body)
                except Exception:  # noqa: BLE001
                    payload = None
                did = _chat_single_device(payload)
            if did:
                key = f"device:{did}"
                return _lookup(key), key
        qa = request.query_params.get("agent_id") or request.query_params.get("agent")
        if qa:
            key = f"agent:{qa}"
            return _lookup(key), key
        return None, f"path:{path}"

    @app.get("/gateway/health")
    async def gateway_health() -> dict[str, Any]:
        await health.refresh(force=True)
        return {
            "ok": True,
            "upstreams": [
                {"url": u, **{k: v for k, v in health.status[u].items()}}
                for u in health.upstreams
            ],
            "routes": dict(routes),
            "route_store": "redis" if route_store is not None else "memory",
        }

    @app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"])
    async def proxy_http(path: str, request: Request) -> Any:
        if not health.upstreams:
            return JSONResponse(status_code=503, content={"detail": "no_upstreams"})
        await health.refresh()
        body = await request.body() if request.method not in ("GET", "HEAD") else None
        mapped, key = _http_key(path, request, body)
        upstream, why = _pick(key, mapped)
        if upstream is None:
            return JSONResponse(status_code=502 if mapped else 503,
                                content={"detail": why, "key": key})
        qs = request.url.query
        target = f"{upstream}/{path}" + (f"?{qs}" if qs else "")
        headers = {k: v for k, v in request.headers.items() if k.lower() not in _HOP}
        client: httpx.AsyncClient = app.state.http_client
        req = client.build_request(request.method, target, headers=headers, content=body)
        try:
            resp = await client.send(req, stream=True)
        except Exception as exc:  # noqa: BLE001
            health.mark_unhealthy(upstream, f"{type(exc).__name__}: {exc}")
            return JSONResponse(status_code=502, content={"detail": "upstream_unreachable",
                                                          "upstream": upstream,
                                                          "error": f"{type(exc).__name__}: {exc}"[:160]})
        out_headers = {k: v for k, v in resp.headers.items() if k.lower() not in _HOP}
        out_headers["X-Gateway-Upstream"] = upstream
        out_headers["X-Gateway-Route"] = why

        async def _gen():
            try:
                async for chunk in resp.aiter_raw():
                    yield chunk
            finally:
                await resp.aclose()

        return StreamingResponse(_gen(), status_code=resp.status_code, headers=out_headers)

    @app.websocket("/{path:path}")
    async def proxy_ws(ws: WebSocket, path: str) -> None:
        from websockets.asyncio.client import connect

        await ws.accept()
        if not health.upstreams:
            await ws.close(code=1013)
            return
        try:
            first = await ws.receive()
        except Exception:  # noqa: BLE001
            return
        if first.get("type") == "websocket.disconnect":
            return
        text = first.get("text")
        binary = first.get("bytes")
        agent_id: str | None = None
        devices: list[str] = []
        if isinstance(text, str):
            try:
                payload = json.loads(text)
            except Exception:  # noqa: BLE001
                payload = None
            if isinstance(payload, dict):
                a = payload.get("agent_id") or payload.get("agent")
                if a:
                    agent_id = str(a)
                if isinstance(payload.get("devices"), list):
                    for d in payload["devices"]:
                        if isinstance(d, dict) and d.get("id"):
                            devices.append(str(d["id"]))
        await health.refresh()
        key = f"agent:{agent_id}" if agent_id else f"ws:{path}"
        mapped = _lookup(key) if agent_id else None
        upstream, why = _pick(key, mapped)
        if upstream is None:
            try:
                await ws.close(code=1013, reason=why)
            except Exception:  # noqa: BLE001
                pass
            return
        learned: list[str] = []
        if agent_id:
            learned.append(key)
            learned.extend(f"device:{d}" for d in devices)
            for k in learned:
                _learn(k, upstream)
        qs = ws.scope.get("query_string", b"").decode("utf-8", "replace")
        ws_url = upstream.replace("https://", "wss://", 1).replace("http://", "ws://", 1)
        ws_url = f"{ws_url}/{path}" + (f"?{qs}" if qs else "")
        try:
            async with connect(ws_url, max_size=None, open_timeout=5) as up:
                if text is not None:
                    await up.send(text)
                elif binary is not None:
                    await up.send(binary)

                async def c2u() -> None:
                    while True:
                        msg = await ws.receive()
                        if msg.get("type") == "websocket.disconnect":
                            return
                        if msg.get("text") is not None:
                            await up.send(msg["text"])
                        elif msg.get("bytes") is not None:
                            await up.send(msg["bytes"])

                async def u2c() -> None:
                    try:
                        async for m in up:
                            if isinstance(m, bytes):
                                await ws.send_bytes(m)
                            else:
                                await ws.send_text(m)
                    except Exception:  # noqa: BLE001
                        return

                async def refresher() -> None:
                    while True:
                        await asyncio.sleep(max(0.2, float(route_refresh)))
                        if route_store is not None:
                            for k in learned:
                                route_store.learn(k, upstream)

                t1 = asyncio.create_task(c2u())
                t2 = asyncio.create_task(u2c())
                t3 = asyncio.create_task(refresher())
                done, pending = await asyncio.wait({t1, t2}, return_when=asyncio.FIRST_COMPLETED)
                t3.cancel()
                for t in pending:
                    t.cancel()
                for t in done:
                    if not t.cancelled():
                        try:
                            t.exception()
                        except Exception:  # noqa: BLE001
                            pass
        except Exception:  # noqa: BLE001
            try:
                await ws.close(code=1011)
            except Exception:  # noqa: BLE001
                pass
            return
        try:
            await ws.close()
        except Exception:  # noqa: BLE001
            pass

    return app
