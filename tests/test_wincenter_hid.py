"""tests/test_wincenter_hid.py — 可选 Windows 中控 HTTP 适配器映射（fake http_post，无网络）。"""
from __future__ import annotations

import pytest

from phonectl.devices.wincenter_hid import WinCenterHidTransport


class Recorder:
    def __init__(self, responses=None):
        self.calls = []
        self.responses = list(responses or [])

    def __call__(self, path, payload):
        self.calls.append((path, dict(payload)))
        if self.responses:
            return self.responses.pop(0)
        return 200, {"code": 0}


def test_session_start_and_command_paths():
    rec = Recorder()
    t = WinCenterHidTransport("http://127.0.0.1:8019", http_post=rec)
    assert t.call({"cmd": "session", "op": "start"}) == {"ok": True}
    assert rec.calls[-1][0] == "/openapi/usbhidSessionStart"
    assert t.call({"cmd": "config", "screen_w": 1170, "screen_h": 2532, "pointer": "absolute"})["ok"] is True
    assert rec.calls[-1] == ("/openapi/usbhidSetScreenSize", {"width": 1170, "height": 2532})
    assert t.call({"cmd": "tap", "x": 10, "y": 20})["ok"] is True
    assert rec.calls[-1] == ("/openapi/usbhidClickPoint", {"x": 10, "y": 20})
    assert t.call({"cmd": "swipe", "x1": 1, "y1": 2, "x2": 3, "y2": 4, "ms": 250})["ok"] is True
    assert rec.calls[-1][0] == "/openapi/usbhidSwipeToPoint"
    assert rec.calls[-1][1] == {"x1": 1, "y1": 2, "x2": 3, "y2": 4, "duration": 250}
    assert t.call({"cmd": "touch", "action": "down", "x": 5, "y": 6})["ok"] is True
    assert rec.calls[-1] == ("/openapi/usbhidTouchDown", {"x": 5, "y": 6})
    assert t.call({"cmd": "touch", "action": "move", "x": 7, "y": 8})["ok"] is True
    assert rec.calls[-1][0] == "/openapi/usbhidTouchMove"
    assert t.call({"cmd": "touch", "action": "up", "x": 9, "y": 10})["ok"] is True
    assert rec.calls[-1][0] == "/openapi/usbhidTouchUp"
    assert t.call({"cmd": "touch", "action": "wat"})["ok"] is False
    assert t.call({"cmd": "key", "system": "home"})["ok"] is True
    assert rec.calls[-1] == ("/openapi/usbhidSystemKey", {"key": "home"})
    assert t.call({"cmd": "key", "mods": ["gui"], "code": "v"})["ok"] is True
    assert rec.calls[-1] == ("/openapi/usbhidKeyPressChar", {"prefix": "gui", "code": "v"})
    assert t.call({"cmd": "text", "text": "你好"})["ok"] is True
    assert rec.calls[-1] == ("/openapi/usbhidInputText", {"text": "你好"})
    assert t.call({"cmd": "clipboard", "op": "paste", "text": "x"})["ok"] is True
    assert rec.calls[-2][0] == "/openapi/usbhidSetClipboard"
    assert rec.calls[-1] == ("/openapi/usbhidKeyPressChar", {"prefix": "gui", "code": "v"})
    assert t.call({"cmd": "wat"})["ok"] is False


def test_session_lazy_start_and_status_and_close():
    rec = Recorder()
    t = WinCenterHidTransport("http://127.0.0.1:8019/", http_post=rec)
    st = t.status()
    assert st["ok"] is True and st["connected"] is False and st["experimental"] is True
    assert rec.calls == []
    assert t.call({"cmd": "tap", "x": 1, "y": 2})["ok"] is True
    assert rec.calls[0][0] == "/openapi/usbhidSessionStart"
    assert rec.calls[1][0] == "/openapi/usbhidClickPoint"
    assert t.status()["connected"] is True
    t.close()
    assert rec.calls[-1][0] == "/openapi/usbhidSessionStop"
    assert t.status()["connected"] is False


def test_errors_http_status_response_and_unreachable():
    t = WinCenterHidTransport(http_post=Recorder([(500, {"error": "boom"})]))
    res = t.call({"cmd": "session", "op": "start"})
    assert res["ok"] is False and "wincenter_http_500" in res["error"]
    assert t.status()["ok"] is False and t.status()["connected"] is False

    t2 = WinCenterHidTransport(http_post=Recorder([(200, {"ok": False, "error": "bad_gate"})]))
    r2 = t2.call({"cmd": "session", "op": "start"})
    assert r2["ok"] is False and "bad_gate" in r2["error"]

    t3 = WinCenterHidTransport(http_post=Recorder([(200, {"code": 400, "msg": "auth"})]))
    r3 = t3.call({"cmd": "session", "op": "start"})
    assert r3["ok"] is False and "auth" in r3["error"]

    t4 = WinCenterHidTransport(http_post=Recorder([(200, {"code": 0})]))

    def boom(path, payload):
        raise RuntimeError("connection refused")
    t4._http_post = boom
    r4 = t4.call({"cmd": "session", "op": "start"})
    assert r4["ok"] is False and "wincenter_error" in r4["error"]


def test_config_validation_and_key_requires_code():
    t = WinCenterHidTransport(http_post=Recorder())
    assert t.call({"cmd": "config", "screen_w": 1000})["ok"] is False
    assert t.call({"cmd": "key", "mods": []})["ok"] is False


def test_real_http_roundtrip_with_local_server():
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    received = []

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length) or b"{}")
            received.append((self.path, body))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"code": 0}).encode())

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        port = srv.server_address[1]
        t = WinCenterHidTransport(f"http://127.0.0.1:{port}")
        assert t.call({"cmd": "session", "op": "start"})["ok"] is True
        assert t.call({"cmd": "tap", "x": 3, "y": 4})["ok"] is True
        assert received[0][0] == "/openapi/usbhidSessionStart"
        assert received[1] == ("/openapi/usbhidClickPoint", {"x": 3, "y": 4})
    finally:
        srv.shutdown()
        srv.server_close()
