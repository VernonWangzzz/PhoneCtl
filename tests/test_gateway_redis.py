"""tests/test_gateway_redis.py — 双网关共享 Redis 路由表（WS 经 gw1 学习，HTTP 经 gw2 命中同一副本）。"""
from __future__ import annotations

import json
import uuid

import httpx

from phonectl.coord import RedisClient
from phonectl.gateway import create_gateway_app
from tests.test_gateway import _free_port, _replica, _start, _stop, _wait


def test_two_gateways_share_redis_routes(redis_url: str):
    from websockets.sync.client import connect

    tag = uuid.uuid4().hex[:8]
    port_a, port_b, port_g1, port_g2 = (_free_port() for _ in range(4))
    ua, ub = f"http://127.0.0.1:{port_a}", f"http://127.0.0.1:{port_b}"
    ug1, ug2 = f"http://127.0.0.1:{port_g1}", f"http://127.0.0.1:{port_g2}"
    by_url = {ua: "A", ub: "B"}
    sa = _start(_replica("A"), port_a)
    sb = _start(_replica("B"), port_b)
    g1 = g2 = None
    rc = RedisClient.from_url(redis_url)
    agent_id = f"agent-{tag}"
    dev_id = f"dev-{tag}"
    run_id = f"run-{tag}"
    keys = [f"phonectl:gw:route:agent:{agent_id}", f"phonectl:gw:route:device:{dev_id}",
            f"phonectl:gw:route:run:{run_id}"]
    try:
        g1 = _start(create_gateway_app([ua, ub], health_interval=0.2, health_timeout=0.5,
                                       redis_url=redis_url, route_ttl=5.0, route_refresh=0.5), port_g1)
        g2 = _start(create_gateway_app([ua, ub], health_interval=0.2, health_timeout=0.5,
                                       redis_url=redis_url, route_ttl=5.0, route_refresh=0.5), port_g2)
        c = httpx.Client(timeout=5.0)

        def _both_healthy() -> bool:
            for ug in (ug1, ug2):
                r = c.get(f"{ug}/gateway/health")
                if r.status_code != 200:
                    return False
                d = r.json()
                if d.get("route_store") != "redis" or not all(u["healthy"] for u in d["upstreams"]):
                    return False
            return True

        _wait(_both_healthy)
        # WS 经 gw1：学习 agent/device 路由到 Redis
        with connect(f"ws://127.0.0.1:{port_g1}/agent/v2/ws?token=t", open_timeout=5) as ws:
            ws.send(json.dumps({"type": "hello", "agent_id": agent_id,
                                "devices": [{"id": dev_id}]}))
            ack = json.loads(ws.recv(timeout=5))
            owner = ack["replica"]
            owner_url = next(u for u, n in by_url.items() if n == owner)
            # 存活期间 refresher 会刷新 TTL（至少键已存在且带 upstream）
            raw = _wait(lambda: rc.get(f"phonectl:gw:route:device:{dev_id}"))
            assert json.loads(raw)["upstream"] == owner_url
            assert json.loads(rc.get(f"phonectl:gw:route:agent:{agent_id}"))["upstream"] == owner_url
            # gw2 的本地 routes 为空，但经 Redis 路由到 owner
            assert c.get(f"{ug2}/gateway/health").json()["routes"] == {}
            obs = c.get(f"{ug2}/devices/{dev_id}/observe")
            assert obs.status_code == 200, obs.text
            assert obs.json()["replica"] == owner and obs.json()["device_id"] == dev_id
            assert obs.headers["x-gateway-upstream"] == owner_url
            assert obs.headers["x-gateway-route"] == "sticky_route"
            who = c.get(f"{ug2}/whoami?agent_id={agent_id}")
            assert who.json()["replica"] == owner
            assert who.headers["x-gateway-upstream"] == owner_url
            # run 路由（控制面写入）经 gw2 命中 owner
            rc.set(f"phonectl:gw:route:run:{run_id}",
                   json.dumps({"upstream": owner_url, "ts": 0}), px=5000)
            re = c.get(f"{ug2}/runs/{run_id}/events")
            assert re.status_code == 200 and re.json() == {"replica": owner, "run_id": run_id}
            assert re.headers["x-gateway-route"] == "sticky_route"
        # 停掉 owner 副本：gw2 经 Redis 查到映射但健康检查失败 → 502（不漂移）
        owner_srv = sa if owner == "A" else sb
        _stop(owner_srv)
        _wait(lambda: not any(x["url"] == owner_url and x["healthy"]
                              for x in c.get(f"{ug2}/gateway/health").json()["upstreams"]))
        dead = c.get(f"{ug2}/devices/{dev_id}/observe")
        assert dead.status_code == 502 and dead.json()["detail"] == "sticky_upstream_unhealthy"
        c.close()
    finally:
        for k in keys:
            try:
                rc.delete(k)
            except Exception:  # noqa: BLE001
                pass
        for s in (sa, sb, g1, g2):
            if s is not None:
                try:
                    _stop(s)
                except Exception:  # noqa: BLE001
                    pass
