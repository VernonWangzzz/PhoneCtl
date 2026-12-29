from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sdk" / "python"))
from phonectl_sdk import PhoneCtlClient, PhoneCtlError  # noqa: E402


def make_client(handler):
    transport = httpx.MockTransport(handler)
    hc = httpx.Client(base_url="http://test.local", transport=transport)
    return PhoneCtlClient("http://test.local", "tok-1", client=hc)


def test_sdk_headers_and_device_flow_methods():
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append((req.method, req.url.path, req.headers.get("x-phonectl-token"), req.content.decode()))
        if req.url.path == "/health":
            return httpx.Response(200, json={"ok": True, "version": "0.1"})
        if req.url.path == "/devices":
            return httpx.Response(200, json=[{"id": "d1", "state": "ready"}])
        if req.url.path == "/devices/d1/screenshot":
            return httpx.Response(200, content=b"\x89PNGfake", headers={"content-type": "image/png"})
        if req.url.path == "/devices/d1/tap":
            return httpx.Response(200, json={"ok": True})
        if req.url.path == "/flows/f1/run":
            return httpx.Response(200, json={"run_id": "r1", "state": "running"})
        if req.url.path == "/runs/r1":
            calls = sum(1 for s in seen if s[1] == "/runs/r1")
            return httpx.Response(200, json={"run_id": "r1", "state": "done" if calls >= 2 else "running"})
        if req.url.path == "/agents/android-1/scripts/run":
            return httpx.Response(200, json={"script_id": "s1", "state": "finished", "result": 42})
        if req.url.path == "/agents/android-1/call":
            return httpx.Response(200, json={"ok": True, "result": {"entries": []}})
        return httpx.Response(404, json={"detail": "not_found"})

    c = make_client(handler)
    assert c.health()["ok"] is True
    assert c.devices()[0]["id"] == "d1"
    assert c.screenshot("d1").startswith(b"\x89PNG")
    assert c.tap("d1", 0.5, 0.25)["ok"] is True
    h = c.run_flow("f1", "d1", {"a": 1})
    assert h["run_id"] == "r1"
    st = c.wait_run("r1", timeout=2, interval=0.01)
    assert st["state"] == "done"
    r = c.run_script("android-1", "params.x * 2", params={"x": 21})
    assert r["result"] == 42
    assert c.call_agent("android-1", "file.list", {"path": ""}) == {"entries": []}
    # URL/headers 检查
    assert seen[0][1] == "/health" and seen[0][2] == "tok-1"
    taps = [s for s in seen if s[1] == "/devices/d1/tap"][0]
    assert json.loads(taps[3]) == {"x": 0.5, "y": 0.25, "norm": True}
    assert c.stream_url("d1") == "http://test.local/devices/d1/stream?token=tok-1"


def test_sdk_error_and_groups_templates_and_stream_url():
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/devices/nope":
            return httpx.Response(404, json={"detail": "unknown_device"})
        if req.url.path == "/groups":
            return httpx.Response(200, json={"aliases": {}, "groups": {"g": ["d1"]}})
        if req.url.path == "/ui-templates" and req.method == "POST":
            return httpx.Response(200, json={"id": "tpl-1", "name": "n"})
        if req.url.path == "/ui-templates":
            return httpx.Response(200, json={"templates": [{"id": "t1"}]})
        return httpx.Response(200, json={"ok": True})

    c = make_client(handler)
    with pytest.raises(PhoneCtlError) as ei:
        c.device("nope")
    assert ei.value.status_code == 404 and ei.value.detail == "unknown_device"
    assert c.targets()["groups"]["g"] == ["d1"]
    assert c.ui_templates()[0]["id"] == "t1"
    assert c.save_ui_template("n", "<p>x</p>")["id"] == "tpl-1"
    assert c.stream_url("d1",).endswith("/devices/d1/stream?token=tok-1")


def test_sdk_chat_sse_parses_events():
    sse = (
        'event: assistant\ndata: {"type":"assistant","content":"思考"}\n\n'
        'event: tool\ndata: {"type":"tool","name":"observe_many","ok":true,"args":{},"result":{}}\n\n'
        'event: done\ndata: {"type":"done","ok":true,"answer":"完成","report":"r.md","devices":["d1"],"dry_run":true,"tokens_used":12}\n\n'
    )

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/api/chat"
        body = json.loads(req.content)
        assert body["template"] == "observe_all" and body["devices"] == "all" and body["dry_run"] is True
        assert body["max_tokens"] == 500 and "goal" not in body
        return httpx.Response(200, content=sse.encode(), headers={"content-type": "text/event-stream"})

    c = make_client(handler)
    res = c.chat_run(None, template="observe_all", devices="all", dry_run=True, max_tokens=500)
    types = [e["type"] for e in res["events"]]
    assert types == ["assistant", "tool", "done"]
    assert res["done"]["ok"] is True and res["done"]["tokens_used"] == 12
    assert res["done"]["devices"] == ["d1"]
