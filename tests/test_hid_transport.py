"""tests/test_hid_transport.py — 串口 JSON-line 传输层（无硬件用 FakeSerial）。"""
from __future__ import annotations

import json

from phonectl.devices.hid_transport import SerialHidTransport


class FakeSerial:
    def __init__(self, responses=None, *, fail_write=False, fail_open=False):
        self.responses = list(responses or [])
        self.writes = []
        self.timeout = None
        self.is_open = True
        self.closed = False
        self.fail_write = fail_write
        self.fail_open = fail_open
        self._buf = b""
        self.open_count = 0

    def write(self, data):
        if self.fail_write:
            raise OSError("write failed")
        self.writes.append(bytes(data))
        if self.responses:
            r = self.responses.pop(0)
            self._buf += (r if isinstance(r, bytes) else str(r).encode("utf-8"))

    def flush(self):
        pass

    def readline(self):
        if not self._buf:
            return b""
        if b"\n" in self._buf:
            line, self._buf = self._buf.split(b"\n", 1)
            return line + b"\n"
        line, self._buf = self._buf, b""
        return line

    def close(self):
        self.closed = True
        self.is_open = False


def _mk(responses=None, **kw):
    holder = {}

    def factory(port, baud, timeout):
        if kw.get("fail_open"):
            raise OSError("no such port")
        s = FakeSerial(responses, fail_write=kw.get("fail_write", False))
        s.open_count = holder.get("opens", 0) + 1
        holder["opens"] = s.open_count
        holder["serial"] = s
        return s

    tr = SerialHidTransport("/dev/fake", baudrate=115200, default_timeout=0.05, serial_factory=factory)
    return tr, holder


def test_call_writes_json_line_and_reads_ack():
    tr, h = _mk(['{"ok":true}\n'])
    res = tr.call({"cmd": "tap", "x": 10, "y": 20})
    assert res == {"ok": True}
    s = h["serial"]
    assert json.loads(s.writes[0].decode()) == {"cmd": "tap", "x": 10, "y": 20}
    assert s.writes[0].endswith(b"\n")


def test_skips_non_json_log_lines():
    tr, _ = _mk(['boot log noise\n{"ok":true,"n":1}\n'])
    assert tr.call({"cmd": "status"}) == {"ok": True, "n": 1}


def test_timeout_returns_error_not_raise():
    tr, _ = _mk([])
    res = tr.call({"cmd": "status"})
    assert res["ok"] is False and res["error"] == "timeout"


def test_bad_json_returns_error():
    tr, _ = _mk(["{not-json}\n"])
    res = tr.call({"cmd": "status"})
    assert res["ok"] is False and "bad_response" in res["error"]


def test_non_object_json_rejected():
    tr, _ = _mk(["[1,2]\n"])
    res = tr.call({"cmd": "status"})
    assert res["ok"] is False and "not_object" in res["error"]


def test_write_exception_closes_and_returns_transport_error():
    tr, h = _mk(['{"ok":true}\n'], fail_write=True)
    res = tr.call({"cmd": "status"})
    assert res["ok"] is False and "transport_error" in res["error"]
    assert tr.connected is False


def test_open_failure_returns_transport_error():
    tr, _ = _mk(fail_open=True)
    res = tr.call({"cmd": "status"})
    assert res["ok"] is False and "transport_error" in res["error"]
    assert tr.connected is False


def test_connect_reuses_open_connection_and_close():
    tr, h = _mk(['{"ok":true}\n', '{"ok":true}\n'])
    assert tr.status()["ok"] is True
    assert tr.status()["ok"] is True
    assert h["opens"] == 1
    tr.close()
    assert tr.connected is False
    # 重新连接会新建串口
    tr.call({"cmd": "status"})
    assert h["opens"] == 2
