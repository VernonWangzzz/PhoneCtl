from __future__ import annotations

import json

import pytest

from phonectl.agent_protocol import (
    BinaryFrame,
    Call,
    ErrorCode,
    ErrorInfo,
    ErrorMessage,
    Event,
    FrameFlags,
    FrameKind,
    Hello,
    Ping,
    Pong,
    ProtocolError,
    Result,
    dump_message,
    pack_frame,
    parse_message,
    unpack_frame,
)


def hello_payload(**over):
    payload = {
        "type": "hello",
        "agent_id": "android-RFCY",
        "name": "SM S931U",
        "version": "0.1.0",
        "devices": [{
            "id": "RFCY",
            "platform": "android",
            "name": "SM S931U",
            "model": "SM-S931U",
            "brand": "samsung",
            "os_version": "15",
            "width": 1080,
            "height": 2340,
            "modes": ["accessibility", "proxy"],
            "capabilities": ["node", "stream"],
        }],
        "capabilities": ["stream.h264"],
        "js_runtime": "rhino",
    }
    payload.update(over)
    return payload


def test_hello_roundtrip_and_unknown_fields():
    raw = json.dumps(hello_payload(extra_top="ignored"))
    msg = parse_message(raw)
    assert isinstance(msg, Hello)
    assert msg.agent_id == "android-RFCY"
    assert msg.devices[0].id == "RFCY"
    assert msg.devices[0].platform == "android"
    assert msg.devices[0].width == 1080
    assert msg.js_runtime == "rhino"
    assert msg.type == "hello"
    dumped = dump_message(msg)
    assert dumped["devices"][0]["modes"] == ["accessibility", "proxy"]
    assert "extra_top" in dumped  # tolerant extra fields preserved


def test_message_union_parse_all_types():
    assert isinstance(parse_message({"type": "hello", "agent_id": "a"}), Hello)
    assert isinstance(parse_message({"type": "hello_ack", "agent_id": "a"}), type(parse_message({"type": "hello_ack", "agent_id": "a"})))
    assert isinstance(parse_message({"type": "ping"}), Ping)
    assert isinstance(parse_message({"type": "pong"}), Pong)
    call = parse_message({"type": "call", "id": "1", "method": "ui.tap", "params": {"x": 0.5}})
    assert isinstance(call, Call) and call.method == "ui.tap" and call.timeout_ms == 30000
    res = parse_message({"type": "result", "id": "1", "ok": True, "data": {"ok": True}})
    assert isinstance(res, Result) and res.data == {"ok": True}
    ev = parse_message({"type": "event", "event": "log", "payload": {"line": "hi"}})
    assert isinstance(ev, Event) and ev.payload["line"] == "hi"
    err = parse_message({"type": "error", "error": {"code": "bad_request", "message": "x"}})
    assert isinstance(err, ErrorMessage) and err.error.code == "bad_request"


def test_result_normalizes_missing_error():
    r = Result(id="9", ok=False)
    assert r.error is not None and r.error.code == ErrorCode.INTERNAL.value
    r2 = Result.model_validate({"type": "result", "id": "9", "ok": False,
                                "error": {"code": "permission_denied", "message": "no access"}})
    assert r2.error is not None and r2.error.code == "permission_denied"


def test_parse_message_errors():
    with pytest.raises(ProtocolError):
        parse_message("{not json")
    with pytest.raises(ProtocolError):
        parse_message('"just a string"')
    with pytest.raises(ProtocolError):
        parse_message({"type": "nope"})
    with pytest.raises(ProtocolError):
        parse_message({"type": "call", "id": "", "method": "x"})
    with pytest.raises(ProtocolError):
        parse_message(b"\xff\xfe")


def test_binary_frame_roundtrip_and_validation():
    payload = b"\xff\xd8" + b"x" * 100 + b"\xff\xd9"
    frame = BinaryFrame(kind=int(FrameKind.JPEG), payload=payload, width=540, height=1170,
                        seq=7, flags=int(FrameFlags.KEYFRAME))
    raw = pack_frame(frame)
    assert len(raw) == 20 + len(payload)
    out = unpack_frame(raw)
    assert out.kind == FrameKind.JPEG
    assert out.payload == payload
    assert (out.width, out.height, out.seq) == (540, 1170, 7)
    assert out.flags & FrameFlags.KEYFRAME

    with pytest.raises(ProtocolError):
        unpack_frame(raw[:10])
    with pytest.raises(ProtocolError):
        unpack_frame(raw[:-1])
    with pytest.raises(ProtocolError):
        unpack_frame(raw + b"extra")
    with pytest.raises(ProtocolError):
        unpack_frame(raw, max_size=10)
    with pytest.raises(ProtocolError):
        pack_frame(BinaryFrame(kind=999, payload=b"x"))
    with pytest.raises(ProtocolError):
        pack_frame(BinaryFrame(kind=1, payload=b"x" * 50), max_size=10)


def test_error_info_and_constants():
    e = ErrorInfo(code=ErrorCode.UNSUPPORTED.value, message="no")
    assert e.details == {}
    assert FrameKind.H264_CONFIG == 4
    assert len(pack_frame(BinaryFrame(kind=int(FrameKind.PNG), payload=b"x"))) == 21
