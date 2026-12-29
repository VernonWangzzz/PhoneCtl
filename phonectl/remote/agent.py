"""远程执行节点：出站 WSS 连到控制面，收到 call 在本地 AppState 上执行。

只做出站连接（不监听端口），适合 NAT/家用网络里的 Mac 或安卓主机。
"""
from __future__ import annotations

import asyncio
import base64
import json
import socket
from typing import Any
from urllib.parse import quote

import websockets

from phonectl.service import AppState


def dispatch(state: AppState, method: str, params: dict[str, Any] | None = None) -> Any:
    """在本地执行一个远程调用（纯同步，便于单测）。"""
    p = params or {}
    did = p.get("device_id")
    if method == "list_devices":
        state.refresh_devices()
        return [d.model_dump() for d in state.pool.list_devices()]
    if method == "observe":
        return state.observe(state.device_id(did)).model_dump()
    if method == "find":
        return state.locate(state.device_id(did), p["target"], by=p.get("by", "auto")).model_dump()
    if method == "tap_text":
        return state.tap_text(state.device_id(did), p["target"], by=p.get("by", "auto")).model_dump()
    if method == "tap_xy":
        state.tap_xy(state.device_id(did), p["x"], p["y"], norm=p.get("norm", True))
        return {"ok": True}
    if method == "swipe":
        state.swipe(state.device_id(did), p["x1"], p["y1"], p["x2"], p["y2"],
                    p.get("duration_ms", 300), norm=p.get("norm", True))
        return {"ok": True}
    if method == "type_text":
        state.type_text(state.device_id(did), p["text"])
        return {"ok": True}
    if method == "wait_text":
        return {"found": state.wait_text(state.device_id(did), p["text"], p.get("timeout", 6.0))}
    if method == "screenshot":
        png = state.screenshot(state.device_id(did))
        return {"b64": base64.b64encode(png).decode(), "bytes": len(png)}
    if method == "flows_list":
        return [{"name": f.name, "description": f.description, "steps": len(f.steps)}
                for f in state.load_flows(p.get("flows")).values()]
    if method == "run_flow":
        res = state.run_sync(p["flow_name"], did, p.get("vars") or {}, flows=p.get("flows"))
        return res.model_dump()
    raise ValueError(f"未知远程方法: {method}")


class RemoteAgent:
    def __init__(self, state: AppState, server_url: str, token: str, name: str = "",
                 agent_id: str | None = None, heartbeat: float = 15.0):
        self.state = state
        self.server_url = server_url
        self.token = token
        self.name = name or socket.gethostname()
        self.agent_id = agent_id or f"{self.name}-{socket.gethostname()}"
        self.heartbeat = heartbeat
        self.connected = False

    def _url(self) -> str:
        sep = "&" if "?" in self.server_url else "?"
        return f"{self.server_url}{sep}token={quote(self.token)}&name={quote(self.name)}"

    async def _handle(self, ws: Any, msg: dict[str, Any]) -> None:
        cid = msg.get("id")
        try:
            result = await asyncio.to_thread(dispatch, self.state, msg.get("method", ""),
                                             msg.get("params") or {})
            payload = {"type": "result", "id": cid, "ok": True, "result": result}
        except Exception as exc:  # noqa: BLE001
            payload = {"type": "result", "id": cid, "ok": False,
                       "error": f"{type(exc).__name__}: {exc}"}
        await ws.send(json.dumps(payload, ensure_ascii=False))

    async def run_once(self) -> None:
        async with websockets.connect(self._url(), ping_interval=max(5.0, self.heartbeat),
                                      max_size=None) as ws:
            self.state.refresh_devices()
            devices = [d.model_dump() for d in self.state.pool.list_devices()]
            await ws.send(json.dumps({"type": "register", "agent_id": self.agent_id,
                                      "name": self.name, "devices": devices}, ensure_ascii=False))
            self.connected = True
            tasks: set[asyncio.Task] = set()
            try:
                async for raw in ws:
                    msg = json.loads(raw)
                    if msg.get("type") == "call":
                        tasks.add(asyncio.create_task(self._handle(ws, msg)))
                    elif msg.get("type") == "ping":
                        await ws.send(json.dumps({"type": "pong"}))
                    for t in list(tasks):
                        if t.done():
                            tasks.discard(t)
            finally:
                self.connected = False
                for t in tasks:
                    t.cancel()

    async def run_forever(self, max_backoff: float = 30.0) -> None:
        backoff = 1.0
        while True:
            try:
                await self.run_once()
                backoff = 1.0
            except (OSError, websockets.WebSocketException) as exc:
                print(f"[remote-agent] 连接断开：{type(exc).__name__}: {exc}；{backoff:.0f}s 后重连")
                await asyncio.sleep(backoff)
                backoff = min(max_backoff, backoff * 2)
