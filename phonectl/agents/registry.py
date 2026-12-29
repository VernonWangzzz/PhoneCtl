"""Agent v1 注册表：管理出站 WS Agent 会话、设备映射、RPC 调用。

与旧的 `phonectl.remote.registry.RemoteRegistry` 并存：
- 旧版：`/agent/ws`，只做远程控制机的简单 call/result；
- 新版：`/agent/v2/ws`，带 hello 能力/设备发现、每设备映射、事件流、超时/错误码。
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import itertools
import threading
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from phonectl.agent_protocol import (
    Call,
    ErrorCode,
    ErrorInfo,
    ErrorMessage,
    Event,
    FrameKind,
    Hello,
    Ping,
    Pong,
    ProtocolError,
    Result,
    dump_message,
    parse_message,
    unpack_frame,
)


class AgentError(RuntimeError):
    """Agent 调用相关错误基类。"""


class AgentOfflineError(AgentError):
    """Agent 不在线 / 设备没有对应 Agent。"""


class AgentTimeoutError(AgentError):
    """Agent RPC 超时。"""


class AgentCallError(AgentError):
    """Agent 返回了 ok=false 的业务错误。"""

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None):
        super().__init__(message or code)
        self.code = code
        self.message = message
        self.details = details or {}


@dataclass
class _Session:
    hello: Hello
    send_json: Callable[[dict[str, Any]], Awaitable[Any]]
    send_bytes: Callable[[bytes], Awaitable[Any]] | None
    loop: asyncio.AbstractEventLoop | None
    connected_at: str
    last_seen: float
    events: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=200))


class AgentRegistry:
    def __init__(self, event_history: int = 200, *,
                 stream_decoder_factory: Callable[[], Any] | None = None,
                 server_handler: Callable[[str, str, dict[str, Any]], Awaitable[Any]] | None = None) -> None:
        self._agents: dict[str, _Session] = {}
        self._pending: dict[str, tuple[str, asyncio.Future]] = {}
        self._device_to_agent: dict[str, str] = {}
        self._seq = itertools.count(1)
        self._event_seq = itertools.count(1)
        self._lock = threading.Lock()
        self._event_history = event_history
        self._stream_decoder_factory = stream_decoder_factory
        self._server_handler = server_handler
        self._decoders: dict[str, Any] = {}
        self._jpeg_latest: dict[str, tuple[float, bytes]] = {}
        self._binary_stats: dict[str, Any] = {"frames": 0, "bytes": 0, "last_kind": None,
                                              "last_size": 0, "last_age": None, "agents": {}}

    @staticmethod
    def _now_iso() -> str:
        return datetime.now().isoformat(timespec="seconds")

    # ---- 会话管理 ----
    def register(
        self,
        hello: Hello | dict[str, Any],
        send_json: Callable[[dict[str, Any]], Awaitable[Any]],
        send_bytes: Callable[[bytes], Awaitable[Any]] | None = None,
    ) -> dict[str, Any]:
        if not isinstance(hello, Hello):
            hello = Hello.model_validate(hello)
        try:
            loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        now = self._now_iso()
        with self._lock:
            old = self._agents.get(hello.agent_id)
            if old is not None:
                for dev in old.hello.devices:
                    if self._device_to_agent.get(dev.id) == hello.agent_id:
                        self._device_to_agent.pop(dev.id, None)
            session = _Session(
                hello=hello,
                send_json=send_json,
                send_bytes=send_bytes,
                loop=loop,
                connected_at=now,
                last_seen=time.time(),
                events=deque(maxlen=self._event_history),
            )
            self._agents[hello.agent_id] = session
            for dev in hello.devices:
                prev_agent = self._device_to_agent.get(dev.id)
                if prev_agent and prev_agent != hello.agent_id:
                    prev = self._agents.get(prev_agent)
                    if prev is not None:
                        prev.hello.devices = [d for d in prev.hello.devices if d.id != dev.id]
                self._device_to_agent[dev.id] = hello.agent_id
        return self._public(session)

    def unregister(self, agent_id: str) -> None:
        with self._lock:
            session = self._agents.pop(agent_id, None)
            if session is not None:
                for dev in session.hello.devices:
                    if self._device_to_agent.get(dev.id) == agent_id:
                        self._device_to_agent.pop(dev.id, None)
            pending = [(cid, fut) for cid, (aid, fut) in self._pending.items() if aid == agent_id]
            for cid, _ in pending:
                self._pending.pop(cid, None)
            dev_ids = [dev.id for dev in session.hello.devices] if session else []
        for _cid, fut in pending:
            if not fut.done():
                fut.set_exception(AgentOfflineError(f"agent {agent_id} 已断开"))
        for dev_id in dev_ids:
            self._close_decoder(dev_id)
            self._jpeg_latest.pop(dev_id, None)

    def _close_decoder(self, device_id: str) -> None:
        with self._lock:
            decoder = self._decoders.pop(device_id, None)
        if decoder is not None:
            try:
                decoder.close()
            except Exception:  # noqa: BLE001
                pass

    def _decoder_for(self, device_id: str) -> Any | None:
        with self._lock:
            dec = self._decoders.get(device_id)
            factory = self._stream_decoder_factory
        if dec is not None:
            return dec
        if factory is None:
            from phonectl.agents.stream import H264JpegDecoder

            factory = H264JpegDecoder
        try:
            dec = factory()
        except Exception:  # noqa: BLE001
            return None
        with self._lock:
            self._decoders[device_id] = dec
        return dec

    # ---- 二进制帧（H.264 解码 / JPEG 直存）----
    def handle_binary(self, agent_id: str, data: bytes) -> None:
        """处理 Agent 发来的二进制帧：H.264/配置帧喂 ffmpeg 解码；JPEG 直存最新帧。"""
        frame = unpack_frame(data)
        with self._lock:
            session = self._agents.get(agent_id)
            if session is None:
                return
            session.last_seen = time.time()
            device_id = session.hello.devices[0].id if session.hello.devices else None
            self._binary_stats["frames"] += 1
            self._binary_stats["bytes"] += len(data)
            self._binary_stats["last_kind"] = frame.kind
            self._binary_stats["last_size"] = len(frame.payload)
            self._binary_stats["last_age"] = time.time()
        if not device_id:
            return
        if frame.kind == int(FrameKind.JPEG) and frame.payload:
            with self._lock:
                self._jpeg_latest[device_id] = (time.time(), bytes(frame.payload))
            return
        if frame.kind in (int(FrameKind.H264), int(FrameKind.H264_CONFIG)) and frame.payload:
            dec = self._decoder_for(device_id)
            if dec is not None:
                dec.feed(bytes(frame.payload))

    def stream_frame(self, device_id: str, max_age: float = 3.0) -> bytes | None:
        """返回该设备最近解码出的 JPEG 帧（无/过期返回 None，调用方回退 RPC 截图）。"""
        with self._lock:
            item = self._jpeg_latest.get(device_id)
            decoder = self._decoders.get(device_id)
        if item is not None and (time.time() - item[0]) <= max_age:
            return item[1]
        if decoder is not None:
            return decoder.fresh(max_age=max_age)
        return None

    def debug_stream_state(self) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            decoders = dict(self._decoders)
            jpeg = dict(self._jpeg_latest)
        out: dict[str, Any] = {"jpeg": {}, "decoders": {}}
        with self._lock:
            stats = dict(self._binary_stats)
        last_age = stats.pop("last_age", None)
        stats["last_age_s"] = round(now - last_age, 2) if last_age else None
        out["binary"] = stats
        for did, (ts, data) in jpeg.items():
            out["jpeg"][did] = {"age_s": round(now - ts, 2), "len": len(data)}
        for did, dec in decoders.items():
            ts = float(getattr(dec, "ts", 0.0) or 0.0)
            out["decoders"][did] = {
                "seq": int(getattr(dec, "seq", 0) or 0),
                "age_s": round(now - ts, 2) if ts else None,
                "has_latest": getattr(dec, "latest", None) is not None,
                "error": getattr(dec, "error", None),
                "closed": getattr(dec, "closed", None),
            }
        return out

    def _public(self, session: _Session) -> dict[str, Any]:
        h = session.hello
        return {
            "agent_id": h.agent_id,
            "name": h.name or h.agent_id,
            "version": h.version,
            "capabilities": list(h.capabilities),
            "js_runtime": h.js_runtime,
            "devices": [d.model_dump(mode="json") for d in h.devices],
            "meta": dict(h.meta),
            "connected_at": session.connected_at,
            "last_seen_age_s": round(max(0.0, time.time() - session.last_seen), 2),
            "online": True,
        }

    def list_agents(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self._public(s) for s in self._agents.values()]

    def get(self, agent_id: str) -> dict[str, Any] | None:
        with self._lock:
            s = self._agents.get(agent_id)
            return self._public(s) if s is not None else None

    def device_ids(self) -> list[str]:
        with self._lock:
            return list(self._device_to_agent)

    def agent_for_device(self, device_id: str) -> str | None:
        with self._lock:
            return self._device_to_agent.get(device_id)

    def events(self, agent_id: str, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            s = self._agents.get(agent_id)
            if s is None:
                return []
            items = list(s.events)
        return items[-limit:]

    # ---- 消息处理 ----
    def set_server_handler(self, handler: Callable[[str, str, dict[str, Any]], Awaitable[Any]] | None) -> None:
        """Agent 反向调用（type=call）时由控制面执行的方法：handler(agent_id, method, params)->data。"""
        self._server_handler = handler

    def resolve(self, agent_id: str, msg: Result | dict[str, Any]) -> None:
        if not isinstance(msg, Result):
            msg = Result.model_validate(msg)
        with self._lock:
            item = self._pending.pop(msg.id, None)
        if item is None:
            return
        aid, fut = item
        if aid != agent_id or fut.done():
            return
        if msg.ok:
            fut.set_result(msg.data)
        else:
            err = msg.error or ErrorInfo(code=ErrorCode.INTERNAL.value, message="agent error")
            fut.set_exception(AgentCallError(err.code, err.message, err.details))

    async def handle_message(self, agent_id: str, payload: str | bytes | dict[str, Any]) -> dict[str, Any] | None:
        """处理已注册 Agent 发来的后续消息；返回需要回给 Agent 的消息（如 pong）。"""
        msg = parse_message(payload)
        with self._lock:
            session = self._agents.get(agent_id)
            if session is not None:
                session.last_seen = time.time()
        if isinstance(msg, Result):
            self.resolve(agent_id, msg)
            return None
        if isinstance(msg, Event):
            with self._lock:
                if session is not None:
                    session.events.append({
                        "id": next(self._event_seq),
                        "ts": self._now_iso(),
                        "event": msg.event,
                        "device_id": msg.device_id,
                        "payload": msg.payload,
                    })
            return None
        if isinstance(msg, Call):
            # Agent → 控制面的反向 RPC（如 vision.ocr / vision.findImage）
            handler = self._server_handler
            if handler is None:
                return dump_message(Result(id=msg.id, ok=False, error=ErrorInfo(
                    code=ErrorCode.UNSUPPORTED.value, message=f"控制面未实现方法: {msg.method}")))
            try:
                data = await handler(agent_id, msg.method, msg.params)
                return dump_message(Result(id=msg.id, ok=True, data=data))
            except PermissionError as exc:
                code = ErrorCode.PERMISSION_DENIED.value
                message = str(exc)
            except ValueError as exc:
                code = ErrorCode.BAD_REQUEST.value
                message = str(exc)
            except KeyError as exc:
                code = ErrorCode.NOT_FOUND.value
                message = str(exc)
            except Exception as exc:  # noqa: BLE001
                code = ErrorCode.INTERNAL.value
                message = f"{type(exc).__name__}: {exc}"
            return dump_message(Result(id=msg.id, ok=False, error=ErrorInfo(code=code, message=message)))
        if isinstance(msg, Ping):
            return dump_message(Pong())
        if isinstance(msg, Hello):
            # hello 只能作为握手首包（由 gateway 注册）；后续重复 hello 忽略并提示
            return dump_message(ErrorMessage(id=None, error=ErrorInfo(
                code=ErrorCode.BAD_REQUEST.value, message="hello 只能作为握手首包")))
        if isinstance(msg, ErrorMessage):
            return None
        return None

    # ---- RPC ----
    async def call(self, agent_id: str, method: str, params: dict[str, Any] | None = None,
                   timeout: float = 30.0) -> Any:
        with self._lock:
            session = self._agents.get(agent_id)
            if session is None:
                raise AgentOfflineError(f"未知或离线 agent: {agent_id}")
            cid = str(next(self._seq))
            loop = asyncio.get_running_loop()
            fut: asyncio.Future = loop.create_future()
            self._pending[cid] = (agent_id, fut)
            send = session.send_json
        try:
            await send({
                "type": "call",
                "id": cid,
                "method": method,
                "params": params or {},
                "timeout_ms": int(timeout * 1000),
            })
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            raise AgentTimeoutError(f"agent {agent_id} 调用 {method} 超时 ({timeout}s)") from None
        finally:
            with self._lock:
                self._pending.pop(cid, None)

    async def call_device(self, device_id: str, method: str, params: dict[str, Any] | None = None,
                          timeout: float = 30.0) -> Any:
        agent_id = self.agent_for_device(device_id)
        if not agent_id:
            raise AgentOfflineError(f"设备 {device_id} 没有在线的 Agent")
        merged = dict(params or {})
        merged.setdefault("device_id", device_id)
        return await self.call(agent_id, method, merged, timeout=timeout)

    def call_sync(self, agent_id: str, method: str, params: dict[str, Any] | None = None,
                  timeout: float = 30.0) -> Any:
        with self._lock:
            session = self._agents.get(agent_id)
        if session is None:
            raise AgentOfflineError(f"未知或离线 agent: {agent_id}")
        loop = session.loop
        if loop is None or not loop.is_running():
            raise AgentError(f"agent {agent_id} 的事件循环不可用（需在线程中运行控制面 loop）")
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            raise AgentError("当前已在事件循环线程内，请改用 await call()")
        fut = asyncio.run_coroutine_threadsafe(self.call(agent_id, method, params, timeout=timeout), loop)
        try:
            return fut.result(timeout + 2.0)
        except concurrent.futures.TimeoutError:
            fut.cancel()
            raise AgentTimeoutError(f"agent {agent_id} 调用 {method} 超时 ({timeout}s)") from None

    def call_device_sync(self, device_id: str, method: str, params: dict[str, Any] | None = None,
                         timeout: float = 30.0) -> Any:
        agent_id = self.agent_for_device(device_id)
        if not agent_id:
            raise AgentOfflineError(f"设备 {device_id} 没有在线的 Agent")
        merged = dict(params or {})
        merged.setdefault("device_id", device_id)
        return self.call_sync(agent_id, method, merged, timeout=timeout)
