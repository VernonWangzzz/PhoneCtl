"""远程 agent 注册表：保存出站 WSS 连接，按调用 id 等待结果。"""
from __future__ import annotations

import asyncio
import itertools
import json
import threading
from datetime import datetime
from typing import Any, Awaitable, Callable


class RemoteRegistry:
    def __init__(self) -> None:
        self._agents: dict[str, dict[str, Any]] = {}
        self._pending: dict[str, tuple[str, asyncio.Future]] = {}
        self._seq = itertools.count(1)
        self._lock = threading.Lock()

    def register(
        self,
        agent_id: str,
        name: str,
        send: Callable[[str], Awaitable[Any]],
        devices: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        info = {
            "agent_id": agent_id,
            "name": name or agent_id,
            "devices": devices or [],
            "connected_at": datetime.now().isoformat(timespec="seconds"),
        }
        with self._lock:
            self._agents[agent_id] = {**info, "send": send}
        return info

    def unregister(self, agent_id: str) -> None:
        with self._lock:
            self._agents.pop(agent_id, None)
            pend = [(cid, fut) for cid, (aid, fut) in self._pending.items() if aid == agent_id]
            for cid, _ in pend:
                self._pending.pop(cid, None)
        for _cid, fut in pend:
            if not fut.done():
                fut.set_exception(RuntimeError(f"agent {agent_id} 已断开"))

    def update_devices(self, agent_id: str, devices: list[dict[str, Any]]) -> None:
        with self._lock:
            if agent_id in self._agents:
                self._agents[agent_id]["devices"] = devices

    def list_agents(self) -> list[dict[str, Any]]:
        with self._lock:
            return [{k: v for k, v in a.items() if k != "send"} for a in self._agents.values()]

    def get(self, agent_id: str) -> dict[str, Any] | None:
        with self._lock:
            a = self._agents.get(agent_id)
            return {k: v for k, v in a.items() if k != "send"} if a else None

    def resolve(self, agent_id: str, msg: dict[str, Any]) -> None:
        with self._lock:
            item = self._pending.pop(str(msg.get("id")), None)
        if not item:
            return
        _aid, fut = item
        if fut.done():
            return
        if msg.get("ok"):
            fut.set_result(msg.get("result"))
        else:
            fut.set_exception(RuntimeError(msg.get("error") or "remote error"))

    async def call(self, agent_id: str, method: str, params: dict[str, Any] | None = None,
                   timeout: float = 30.0) -> Any:
        with self._lock:
            agent = self._agents.get(agent_id)
            if agent is None:
                raise KeyError(f"未知 agent: {agent_id}")
            cid = str(next(self._seq))
            loop = asyncio.get_running_loop()
            fut: asyncio.Future = loop.create_future()
            self._pending[cid] = (agent_id, fut)
            send = agent["send"]
        try:
            await send(json.dumps({"type": "call", "id": cid, "method": method,
                                   "params": params or {}}, ensure_ascii=False))
            return await asyncio.wait_for(fut, timeout)
        finally:
            with self._lock:
                self._pending.pop(cid, None)
