"""tests/test_gateway.py — 控制面 sticky 网关（HRW 路由 + 真实双副本/网关进程实测）。"""
from __future__ import annotations

import json
import socket
import threading
import time
from typing import Any

import httpx
import pytest
import uvicorn
from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import JSONResponse

from phonectl.cli import main as cli_main
from phonectl.gateway import create_gateway_app, hrw_pick


def test_hrw_pick_deterministic_and_minimal_remap():
    ups = ["http://a:1", "http://b:1", "http://c:1"]
    keys = [f"device:dev-{i}" for i in range(300)]
    first = {k: hrw_pick(k, ups) for k in keys}
    assert first == {k: hrw_pick(k, ups) for k in keys}
    # 三台上游都分到 key
    assert set(first.values()) == set(ups)
    # 移除一台：原本不在它上面的 key 不受影响
    remaining = ["http://a:1", "http://c:1"]
    remapped = {k: hrw_pick(k, remaining) for k in keys}
    for k in keys:
        if first[k] in remaining:
            assert remapped[k] == first[k]
    assert any(first[k] == "http://b:1" and remapped[k] in remaining for k in keys)
    # 剩余集不变时结果稳定
    assert remapped == {k: hrw_pick(k, remaining) for k in keys}


def test_gateway_cli_usage_errors(capsys, monkeypatch):
    monkeypatch.delenv("PHONECTL_GATEWAY_UPSTREAMS", raising=False)
    assert cli_main(["gateway"]) == 2 and "upstreams" in capsys.readouterr().err
    assert cli_main(["gateway", "--upstreams", "ftp://x:1"]) == 2
    assert "http://" in capsys.readouterr().err


# ---------------------------------------------------------------- 真实 uvicorn 后端/网关
class _Server(uvicorn.Server):
    def install_signal_handlers(self) -> None:  # 线程里跑，不装信号处理
        pass


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _start(app: Any, port: int) -> _Server:
    cfg = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", lifespan="on", ws="websockets")
    srv = _Server(cfg)
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    for _ in range(150):
        if srv.started:
            return srv
        time.sleep(0.03)
    raise RuntimeError(f"uvicorn 未启动: {port}")


def _stop(srv: _Server) -> None:
    srv.should_exit = True
    for _ in range(100):
        if not srv.started:
            break
        time.sleep(0.03)


def _replica(name: str) -> FastAPI:
    app = FastAPI()

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {"ok": True, "replica": name}

    @app.get("/whoami")
    async def whoami(request: Request) -> dict[str, Any]:
        return {"replica": name, "path": request.url.path, "agent_id": request.query_params.get("agent_id")}

    @app.post("/devices/{dev}/tap")
    async def tap(dev: str, request: Request) -> dict[str, Any]:
        return {"replica": name, "device": dev, "body": await request.json()}

    @app.get("/devices/{dev}/observe")
    async def observe(dev: str) -> dict[str, Any]:
        return {"replica": name, "device_id": dev, "screen_text": f"{name}:屏幕"}

    @app.get("/runs/{run_id}/events")
    async def run_events(run_id: str) -> dict[str, Any]:
        return {"replica": name, "run_id": run_id}

    @app.post("/api/chat")
    async def api_chat(request: Request) -> dict[str, Any]:
        body = await request.json()
        return {"replica": name, "goal": body.get("goal"), "device_id": body.get("device_id")}

    @app.get("/devices/{dev}/stream")
    async def stream(dev: str):
        from fastapi.responses import StreamingResponse

        def gen():
            for i in range(3):
                yield f"frame-{i}\n".encode()

        return StreamingResponse(gen(), media_type="text/plain")

    @app.websocket("/agent/v2/ws")
    async def agent_ws(ws: WebSocket) -> None:
        await ws.accept()
        try:
            msg = await ws.receive_json()
            await ws.send_json({"type": "hello_ack", "replica": name, "agent_id": msg.get("agent_id")})
            while True:
                m = await ws.receive_text()
                await ws.send_json({"type": "echo", "replica": name, "msg": m})
        except Exception:  # noqa: BLE001
            pass

    return app


def _wait(pred, timeout: float = 8.0, interval: float = 0.05):
    t0 = time.time()
    last = None
    while time.time() - t0 < timeout:
        last = pred()
        if last:
            return last
        time.sleep(interval)
    raise AssertionError(f"等待超时: {last!r}")


def test_sticky_gateway_end_to_end_http_ws_learned_route_and_failover():
    from websockets.sync.client import connect

    port_a, port_b, port_g = _free_port(), _free_port(), _free_port()
    ua, ub, ug = f"http://127.0.0.1:{port_a}", f"http://127.0.0.1:{port_b}", f"http://127.0.0.1:{port_g}"
    by_url = {ua: "A", ub: "B"}
    sa = _start(_replica("A"), port_a)
    sb = _start(_replica("B"), port_b)
    gw = None
    try:
        gw = _start(create_gateway_app([ua, ub], health_interval=0.2, health_timeout=0.5), port_g)
        c = httpx.Client(timeout=5.0)
        h = _wait(lambda: (lambda r: r.json() if r.status_code == 200 and all(
            u["healthy"] for u in r.json()["upstreams"]) else None)(c.get(f"{ug}/gateway/health")))

        # HTTP 非 sticky：按 path 哈希稳定
        r1 = c.get(f"{ug}/whoami")
        r2 = c.get(f"{ug}/whoami")
        assert r1.status_code == 200 and r1.json()["replica"] == r2.json()["replica"]
        assert r1.headers["x-gateway-upstream"] in (ua, ub)
        assert r1.json()["replica"] == by_url[r1.headers["x-gateway-upstream"]]
        assert r1.headers["x-gateway-route"] == "hash"
        # POST body 透传 + 流式响应透传
        dev_any = "dev-unknown"
        tp = c.post(f"{ug}/devices/{dev_any}/tap", json={"x": 0.5, "y": 0.5})
        assert tp.status_code == 200 and tp.json() == {
            "replica": tp.json()["replica"], "device": dev_any, "body": {"x": 0.5, "y": 0.5}}
        # 同一设备哈希稳定
        o1 = c.get(f"{ug}/devices/{dev_any}/observe")
        o2 = c.get(f"{ug}/devices/{dev_any}/observe")
        assert o1.json()["replica"] == o2.json()["replica"]
        st = c.get(f"{ug}/devices/{dev_any}/stream")
        assert st.status_code == 200 and st.text == "frame-0\nframe-1\nframe-2\n"

        # Agent WS：hello 决定副本并学习 agent/device 映射
        with connect(f"ws://127.0.0.1:{port_g}/agent/v2/ws?token=t", open_timeout=5) as ws:
            ws.send(json.dumps({"type": "hello", "agent_id": "agent-A",
                                "devices": [{"id": "devA"}, {"id": "devB"}]}))
            ack = json.loads(ws.recv(timeout=5))
            assert ack["type"] == "hello_ack" and ack["agent_id"] == "agent-A"
            owner = ack["replica"]
            ws.send("ping")
            echo = json.loads(ws.recv(timeout=5))
            assert echo == {"type": "echo", "replica": owner, "msg": "ping"}
        owner_url = next(u for u, n in by_url.items() if n == owner)
        # 学习到的设备映射：/devices/devA/observe 打到拥有该 Agent 的副本
        oa = c.get(f"{ug}/devices/devA/observe")
        assert oa.status_code == 200 and oa.json()["replica"] == owner
        assert oa.headers["x-gateway-upstream"] == owner_url
        assert oa.headers["x-gateway-route"] == "sticky_route"
        # /api/chat：body device_id / query / header 均可路由到设备 owner
        ch1 = c.post(f"{ug}/api/chat", json={"goal": "hi", "device_id": "devA"})
        assert ch1.status_code == 200 and ch1.json()["replica"] == owner
        assert ch1.json()["device_id"] == "devA"
        assert ch1.headers["x-gateway-route"] == "sticky_route"
        ch2 = c.post(f"{ug}/api/chat?device_id=devA", json={"goal": "hi"})
        assert ch2.status_code == 200 and ch2.json()["replica"] == owner
        assert ch2.json()["goal"] == "hi"
        ch3 = c.post(f"{ug}/api/chat", json={"goal": "hi"},
                     headers={"X-Device-Id": "devA"})
        assert ch3.status_code == 200 and ch3.json()["replica"] == owner
        # 单设备 devices 选择器（字符串 / id: / dict single / ids 单元素）也能 sticky 到 owner
        for sel in ("devA", "id:devA", {"mode": "single", "device_id": "devA"},
                    {"device_id": "devA"}, {"mode": "ids", "device_ids": ["devA"]}):
            chs = c.post(f"{ug}/api/chat", json={"goal": "hi", "devices": sel})
            assert chs.status_code == 200 and chs.json()["replica"] == owner, sel
            assert chs.headers["x-gateway-route"] == "sticky_route", sel
        # 多设备选择器（all / 逗号列表）不 sticky：按 path 哈希
        for sel in ("all", "devA,devB"):
            chm = c.post(f"{ug}/api/chat", json={"goal": "hi", "devices": sel})
            assert chm.status_code == 200
            assert chm.headers["x-gateway-route"] == "hash", sel
        # query agent_id 也 sticky
        q = c.get(f"{ug}/whoami?agent_id=agent-A")
        assert q.json()["replica"] == owner and q.headers["x-gateway-route"] == "sticky_route"
        # 显式 X-Sticky-Key（原始 key）按哈希稳定且可指定映射键
        k1 = c.get(f"{ug}/whoami", headers={"X-Sticky-Key": "agent:agent-A"})
        assert k1.json()["replica"] == owner
        # 重连同 agent 仍回到同一副本（即使 health 变化/重新哈希也可能不同，映射优先）
        with connect(f"ws://127.0.0.1:{port_g}/agent/v2/ws", open_timeout=5) as ws2:
            ws2.send(json.dumps({"type": "hello", "agent_id": "agent-A", "devices": []}))
            ack2 = json.loads(ws2.recv(timeout=5))
            assert ack2["replica"] == owner
        health = c.get(f"{ug}/gateway/health").json()
        assert health["routes"]["agent:agent-A"] == owner_url
        assert health["routes"]["device:devA"] == owner_url and health["routes"]["device:devB"] == owner_url

        # 拥有该 Agent 的副本下线：sticky 请求返回 502（不漂移），非 sticky 走存活副本
        owner_srv, other_srv = (sa, sb) if owner == "A" else (sb, sa)
        other_url = ub if owner == "A" else ua
        _stop(owner_srv)
        _wait(lambda: (lambda r: not any(x["url"] == owner_url and x["healthy"] for x in r.json()["upstreams"]))(
            c.get(f"{ug}/gateway/health")))
        dead = c.get(f"{ug}/devices/devA/observe")
        assert dead.status_code == 502 and dead.json()["detail"] == "sticky_upstream_unhealthy"
        w = c.get(f"{ug}/whoami")
        assert w.status_code == 200 and w.headers["x-gateway-upstream"] == other_url
        # 全部下线 → 503
        _stop(other_srv)
        _wait(lambda: (lambda r: all(not x["healthy"] for x in r.json()["upstreams"]))(
            c.get(f"{ug}/gateway/health")))
        down = c.get(f"{ug}/whoami")
        assert down.status_code == 503 and down.json()["detail"] == "no_healthy_upstream"
        c.close()
    finally:
        for s in (sa, sb, gw):
            if s is not None:
                try:
                    _stop(s)
                except Exception:  # noqa: BLE001
                    pass
