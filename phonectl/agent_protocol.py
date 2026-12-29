"""Agent RPC v1 协议：设备端 Agent ⇄ 控制面的 JSON 信封 + 二进制帧头。

设计目标（见 docs/protocol/agent-v1.md）：
- 单一出站 WebSocket：Agent 主动连控制面；JSON 文本消息 + 可选二进制帧（截图/视频流）。
- 消息用 `type` 字段判别：hello / hello_ack / call / result / event / ping / pong。
- 所有模型容忍未知字段（extra="allow"），便于向后兼容新增能力。
"""
from __future__ import annotations

import json
import struct
from dataclasses import dataclass
from enum import Enum, IntFlag, IntEnum
from typing import Any, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, model_validator

MAX_FRAME_BYTES = 16 * 1024 * 1024
FRAME_HEADER_STRUCT = struct.Struct(">BBHIIII")  # kind, flags, reserved, width, height, seq, size
FRAME_HEADER_SIZE = FRAME_HEADER_STRUCT.size  # 20 bytes


class ErrorCode(str, Enum):
    BAD_REQUEST = "bad_request"
    UNAUTHORIZED = "unauthorized"
    NOT_FOUND = "not_found"
    UNSUPPORTED = "unsupported"
    PERMISSION_DENIED = "permission_denied"
    DEVICE_OFFLINE = "device_offline"
    TIMEOUT = "timeout"
    SCRIPT_ERROR = "script_error"
    INTERNAL = "internal"


class FrameKind(IntEnum):
    JPEG = 1
    PNG = 2
    H264 = 3
    H264_CONFIG = 4


class FrameFlags(IntFlag):
    KEYFRAME = 1
    CONFIG = 2


class ProtocolError(ValueError):
    """协议层错误：非法 JSON / 未知消息类型 / 二进制帧头或长度不合法。"""


class _Msg(BaseModel):
    model_config = ConfigDict(extra="allow")


class DeviceDescriptor(_Msg):
    id: str = Field(min_length=1)
    platform: Literal["android", "ios", "harmony", "pc", "web", "unknown"] = "unknown"
    name: str = ""
    model: str | None = None
    brand: str | None = None
    os_version: str | None = None
    width: int = Field(default=0, ge=0)
    height: int = Field(default=0, ge=0)
    modes: list[str] = Field(default_factory=list)
    capabilities: list[str] = Field(default_factory=list)
    extra: dict[str, Any] = Field(default_factory=dict)


class Hello(_Msg):
    type: Literal["hello"] = "hello"
    agent_id: str = Field(min_length=1)
    name: str = ""
    version: str = "0.1.0"
    devices: list[DeviceDescriptor] = Field(default_factory=list)
    capabilities: list[str] = Field(default_factory=list)
    js_runtime: str | None = None
    meta: dict[str, Any] = Field(default_factory=dict)


class HelloAck(_Msg):
    type: Literal["hello_ack"] = "hello_ack"
    agent_id: str
    heartbeat_s: float = 15.0


class ErrorInfo(_Msg):
    code: str = ErrorCode.INTERNAL.value
    message: str = ""
    details: dict[str, Any] = Field(default_factory=dict)


class Call(_Msg):
    type: Literal["call"] = "call"
    id: str = Field(min_length=1)
    method: str = Field(min_length=1)
    params: dict[str, Any] = Field(default_factory=dict)
    timeout_ms: int = Field(default=30_000, ge=1, le=3_600_000)


class Result(_Msg):
    type: Literal["result"] = "result"
    id: str = Field(min_length=1)
    ok: bool
    data: Any = None
    error: ErrorInfo | None = None

    @model_validator(mode="after")
    def _normalize_error(self) -> "Result":
        if not self.ok and self.error is None:
            self.error = ErrorInfo(code=ErrorCode.INTERNAL.value, message="unknown agent error")
        return self


class Event(_Msg):
    type: Literal["event"] = "event"
    event: str = Field(min_length=1)
    device_id: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)


class Ping(_Msg):
    type: Literal["ping"] = "ping"


class Pong(_Msg):
    type: Literal["pong"] = "pong"


class ErrorMessage(_Msg):
    type: Literal["error"] = "error"
    id: str | None = None
    error: ErrorInfo


AgentMessage = Union[Hello, HelloAck, Call, Result, Event, Ping, Pong, ErrorMessage]
_MESSAGE_ADAPTER: TypeAdapter[AgentMessage] = TypeAdapter(AgentMessage)


def parse_message(raw: str | bytes | dict[str, Any] | AgentMessage) -> AgentMessage:
    """解析一条 JSON 文本消息；未知 type / 非 JSON / 校验失败统一抛 ProtocolError。"""
    if isinstance(raw, (Hello, HelloAck, Call, Result, Event, Ping, Pong, ErrorMessage)):
        return raw
    if isinstance(raw, (bytes, bytearray)):
        try:
            raw = bytes(raw).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ProtocolError(f"消息不是合法 UTF-8: {exc}") from exc
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ProtocolError(f"消息不是合法 JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise ProtocolError("消息必须是 JSON 对象")
    try:
        return _MESSAGE_ADAPTER.validate_python(raw)
    except ValidationError as exc:
        raise ProtocolError(f"消息校验失败: {exc.errors()[:2]}") from exc


def dump_message(msg: AgentMessage) -> dict[str, Any]:
    return msg.model_dump(mode="json", exclude_none=True)


@dataclass(frozen=True)
class BinaryFrame:
    kind: int
    payload: bytes
    width: int = 0
    height: int = 0
    seq: int = 0
    flags: int = 0


def pack_frame(frame: BinaryFrame, *, max_size: int = MAX_FRAME_BYTES) -> bytes:
    payload = bytes(frame.payload)
    size = len(payload)
    if size > max_size:
        raise ProtocolError(f"二进制帧过大: {size} > {max_size}")
    for name, value, bits in (("kind", frame.kind, 8), ("flags", frame.flags, 8),
                              ("width", frame.width, 32), ("height", frame.height, 32),
                              ("seq", frame.seq, 32)):
        if not isinstance(value, int) or value < 0 or value >= (1 << bits):
            raise ProtocolError(f"二进制帧头字段 {name} 非法: {value!r}")
    header = FRAME_HEADER_STRUCT.pack(frame.kind, frame.flags, 0, frame.width, frame.height,
                                      frame.seq, size)
    return header + payload


def unpack_frame(data: bytes, *, max_size: int = MAX_FRAME_BYTES) -> BinaryFrame:
    raw = bytes(data)
    if len(raw) < FRAME_HEADER_SIZE:
        raise ProtocolError(f"二进制帧头不完整: {len(raw)} < {FRAME_HEADER_SIZE}")
    kind, flags, _reserved, width, height, seq, size = FRAME_HEADER_STRUCT.unpack(
        raw[:FRAME_HEADER_SIZE])
    if size > max_size:
        raise ProtocolError(f"二进制帧过大: {size} > {max_size}")
    if len(raw) != FRAME_HEADER_SIZE + size:
        raise ProtocolError(f"二进制帧长度不匹配: 头声明 {size}，实际 {len(raw) - FRAME_HEADER_SIZE}")
    return BinaryFrame(kind=kind, payload=raw[FRAME_HEADER_SIZE:], width=width, height=height,
                       seq=seq, flags=flags)
