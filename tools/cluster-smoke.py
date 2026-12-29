#!/usr/bin/env python3
"""集群端到端验收（双控制副本 + sticky 网关 + Postgres/Redis 共享状态）。

用法（需外部提供 Postgres 与 Redis；本脚本不启动容器）：
  PHONECTL_TEST_POSTGRES_DSN=postgresql://phonectl:pass@127.0.0.1:55432/phonectl \
  PHONECTL_TEST_REDIS_URL=redis://127.0.0.1:56379 \
  .venv/bin/python tools/cluster-smoke.py

验收点：两副本健康 + /cluster/status 看到 2 副本；网关 /gateway/health 为 redis 路由且上游健康；
Agent 经网关 WS 连接并 hello；网关把 agent/device 路由写入 Redis；两副本 /cluster/status 可见在线 Agent
与设备归属；/metrics 暴露集群 gauge。失败退出码 1，输出 JSON 摘要。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def wait_http(url: str, token: str, timeout: float = 25.0, want_status: int | None = None) -> dict | list:
    import urllib.error
    import urllib.request

    t0 = time.time()
    last = ""
    while time.time() - t0 < timeout:
        req = urllib.request.Request(url, headers={"X-PhoneCtl-Token": token})
        try:
            with urllib.request.urlopen(req, timeout=3) as r:
                body = r.read().decode("utf-8", "replace")
                if want_status is None or r.status == want_status:
                    try:
                        return json.loads(body)
                    except Exception:  # noqa: BLE001
                        return body  # type: ignore[return-value]
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}"
        except Exception as e:  # noqa: BLE001
            last = type(e).__name__
        time.sleep(0.3)
    raise RuntimeError(f"等待 {url} 超时: {last}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--postgres-dsn", default=os.environ.get("PHONECTL_TEST_POSTGRES_DSN")
                    or os.environ.get("PHONECTL_POSTGRES_DSN") or "")
    ap.add_argument("--redis-url", default=os.environ.get("PHONECTL_TEST_REDIS_URL")
                    or os.environ.get("PHONECTL_REDIS_URL") or "")
    ap.add_argument("--token", default="smoke-master-token")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    if not args.postgres_dsn or not args.redis_url:
        print("需要 --postgres-dsn 与 --redis-url（或 PHONECTL_TEST_* env）", file=sys.stderr)
        return 2
    import httpx
    from websockets.sync.client import connect as ws_connect

    # 清理上次 smoke 残留的路由键（共享 Redis 上路径/agent 路由 TTL 内仍有效会指向已关闭端口）
    try:
        from phonectl.coord import RedisClient
        _r = RedisClient.from_url(args.redis_url)
        cur = "0"
        for _ in range(100):
            rep = _r.command("SCAN", cur, "MATCH", "phonectl:gw:route:*", "COUNT", 200)
            cur = rep[0].decode() if isinstance(rep[0], bytes) else str(rep[0])
            for k in (rep[1] or []):
                _r.command("DEL", k.decode() if isinstance(k, bytes) else str(k))
            if cur == "0":
                break
    except Exception:  # noqa: BLE001
        pass
    tmpdir = Path(tempfile.mkdtemp(prefix="phonectl-cluster-smoke-"))
    procs: list[subprocess.Popen] = []
    steps: list[dict] = []
    ok = False
    pa, pb, pgw = free_port(), free_port(), free_port()
    urls = {"a": f"http://127.0.0.1:{pa}", "b": f"http://127.0.0.1:{pb}", "gw": f"http://127.0.0.1:{pgw}"}
    env_base = {k: v for k, v in os.environ.items() if not k.startswith("PHONECTL_")}
    env_base.update({
        "PHONECTL_DB_BACKEND": "postgres",
        "PHONECTL_POSTGRES_DSN": args.postgres_dsn,
        "PHONECTL_REDIS_URL": args.redis_url,
        "PHONECTL_TOKEN": args.token,
        "PHONECTL_HOST": "127.0.0.1",
        "PHONECTL_REPLICA_HEARTBEAT": "2",
        "PHONECTL_TENANT_DB": str(tmpdir / "tenants.db"),
        "PHONECTL_CLOUD_DB": str(tmpdir / "tenants.db"),
        "PYTHONUNBUFFERED": "1",
    })
    logs = []
    try:
        for name, port in (("a", pa), ("b", pb)):
            env = dict(env_base)
            env.update({"PHONECTL_HTTP_PORT": str(port), "PHONECTL_MCP_PORT": str(free_port()),
                        "PHONECTL_DATA": str(tmpdir / name),
                        "PHONECTL_REPLICA_ID": f"rep-{name}",
                        "PHONECTL_REPLICA_URL": urls[name]})
            (tmpdir / name).mkdir(parents=True, exist_ok=True)
            fh = open(tmpdir / f"{name}.log", "wb")
            logs.append(fh)
            procs.append(subprocess.Popen([sys.executable, "-m", "phonectl", "serve"],
                                          cwd=ROOT, env=env, stdout=fh, stderr=subprocess.STDOUT))
        for name in ("a", "b"):
            h = wait_http(f"{urls[name]}/health", "", 30)
            steps.append({"step": f"health_{name}", "ok": True, "data": h})
        env = dict(env_base)
        fh = open(tmpdir / "gw.log", "wb")
        logs.append(fh)
        procs.append(subprocess.Popen([
            sys.executable, "-m", "phonectl", "gateway",
            "--upstreams", f"{urls['a']},{urls['b']}", "--host", "127.0.0.1", "--port", str(pgw),
            "--redis-url", args.redis_url, "--health-interval", "1", "--route-ttl", "30"],
            cwd=ROOT, env=env, stdout=fh, stderr=subprocess.STDOUT))
        gh = wait_http(f"{urls['gw']}/gateway/health", args.token, 20)
        ups = gh.get("upstreams") or []
        if isinstance(ups, dict):
            ups = [{"url": k, **v} if isinstance(v, dict) else {"url": k, "healthy": v} for k, v in ups.items()]
        healthy = [u.get("url") for u in ups if isinstance(u, dict) and u.get("healthy")]
        assert gh.get("route_store") == "redis", gh
        assert len(healthy) == 2, gh
        steps.append({"step": "gateway_health_redis", "ok": True, "upstreams": healthy})
        st = wait_http(f"{urls['a']}/cluster/status", args.token, 20)
        assert st.get("enabled") is True and len(st.get("replicas") or []) >= 2, st
        steps.append({"step": "cluster_status_replicas", "ok": True, "replicas": len(st.get("replicas") or [])})
        import threading
        import uuid as _uuid

        tag = _uuid.uuid4().hex[:6]
        agent_id, dev_id = f"smoke-agent-{tag}", f"dev-smoke-{tag}"
        flow_file = tmpdir / "flows.json"
        flow_file.write_text(json.dumps({
            "_说明": "cluster smoke",
            "demo": {"description": "sse", "steps": ["log hi", "sleep 0.25"]},
            "slow": {"description": "quota", "steps": ["sleep 1.0"]},
        }, ensure_ascii=False), encoding="utf-8")
        H = {"X-PhoneCtl-Token": args.token}
        # 多副本集群模式 flows 存在共享 ConfigStore：先把 demo/slow 保存到 master 自定义路径 key
        for fname, fdef in (("demo", {"description": "sse", "steps": ["log hi", "sleep 0.25"]}),
                            ("slow", {"description": "quota", "steps": ["sleep 1.0"]})):
            rsave = httpx.post(f"{urls['a']}/flows/save", headers=H,
                               json={"name": fname, "flows": str(flow_file), "flow": fdef}, timeout=5)
            assert rsave.status_code == 200, rsave.text

        class Responder:
            def __init__(self, ws):
                self.ws = ws
                self.calls = []
                self.stop = False
                self.t = threading.Thread(target=self._run, daemon=True)
                self.t.start()

            def _run(self):
                while not self.stop:
                    try:
                        msg = json.loads(self.ws.recv(timeout=0.2))
                    except Exception as e:  # noqa: BLE001
                        if "Timeout" in type(e).__name__ or "timeout" in str(e).lower():
                            continue
                        return
                    if msg.get("type") == "call":
                        self.calls.append(msg.get("method"))
                        try:
                            self.ws.send(json.dumps({"type": "result", "id": msg.get("id"), "ok": True,
                                                     "data": {"screen_text": "smoke screen", "nodes": []}}))
                        except Exception:  # noqa: BLE001
                            return

            def close(self):
                self.stop = True
                self.t.join(timeout=1)

        def _clear_routes(rcl_):
            cur = "0"
            for _ in range(100):
                rep = rcl_.command("SCAN", cur, "MATCH", "phonectl:gw:route:*", "COUNT", 200)
                cur = rep[0].decode() if isinstance(rep[0], bytes) else str(rep[0])
                for k in (rep[1] or []):
                    rcl_.command("DEL", k.decode() if isinstance(k, bytes) else str(k))
                if cur == "0":
                    break

        # Agent 经网关 WS 连接 + hello（网关学习并通过 Redis 写路由）
        hello = {"type": "hello", "agent_id": agent_id, "name": "smoke", "version": "0.1.0",
                 "devices": [{"id": dev_id, "platform": "android", "name": "smoke-dev",
                              "width": 1080, "height": 2340, "modes": ["accessibility"],
                              "capabilities": ["node"]}],
                 "capabilities": [], "js_runtime": "rhino"}
        from phonectl.coord import RedisClient

        rcl = RedisClient.from_url(args.redis_url)
        ws = ws_connect(f"ws://127.0.0.1:{pgw}/agent/v2/ws?token={args.token}", open_timeout=10,
                        close_timeout=2)
        ws.send(json.dumps(hello))
        ack = json.loads(ws.recv(timeout=10))
        assert ack.get("type") == "hello_ack", ack
        resp = Responder(ws)
        try:
            deadline = time.time() + 10
            found = None
            while time.time() < deadline:
                gh2 = httpx.get(f"{urls['gw']}/gateway/health", headers=H, timeout=3).json()
                if f"agent:{agent_id}" in (gh2.get("routes") or {}):
                    found = gh2["routes"][f"agent:{agent_id}"]
                    break
                time.sleep(0.2)
            assert found, "网关未学习 agent 路由"
            raw = rcl.get(f"phonectl:gw:route:agent:{agent_id}")
            owner_url = json.loads(raw)["upstream"]
            assert owner_url in (urls["a"], urls["b"]), raw
            other_url = urls["b"] if owner_url == urls["a"] else urls["a"]
            steps.append({"step": "gateway_ws_hello_redis_route", "ok": True, "upstream": owner_url})

            def _n(v):
                return len(v) if isinstance(v, (list, dict)) else int(v or 0)
            st2 = wait_http(f"{other_url}/cluster/status", args.token, 10)
            assert _n(st2.get("online_agents", st2.get("agents"))) >= 1 and _n(st2.get("device_owners")) >= 1, st2
            steps.append({"step": "presence_agent_and_device_owner", "ok": True,
                          "agents": _n(st2.get("online_agents", st2.get("agents"))),
                          "device_owners": _n(st2.get("device_owners"))})

            # 跨副本队列：经非 owner 副本入队，owner 副本 worker 派发一次
            rq = httpx.post(f"{other_url}/queue/tasks", headers=H, json={
                "method": "observe", "device_id": dev_id, "params": {}, "timeout_s": 8,
                "max_attempts": 2}, timeout=5)
            assert rq.status_code == 200, rq.text
            tid = rq.json()["task"]["id"]
            assert rq.json()["task"]["agent_id"] == agent_id
            done = None
            deadline = time.time() + 10
            while time.time() < deadline:
                tj = httpx.get(f"{owner_url}/queue/tasks/{tid}", headers=H, timeout=3).json()
                if tj.get("status") == "done":
                    done = tj
                    break
                assert tj.get("status") not in ("failed", "error"), tj
                time.sleep(0.1)
            assert done and done["attempts"] == 1 and resp.calls.count("observe") == 1, (done, resp.calls)
            steps.append({"step": "queue_cross_replica_once", "ok": True, "task_id": tid})

            # 跨副本 SSE：在 owner 跑流程，另一副本订阅 /runs/{id}/events
            rr = httpx.post(f"{owner_url}/flows/demo/run", headers=H, json={
                "device_id": dev_id, "flows": str(flow_file)}, timeout=5)
            assert rr.status_code == 200, rr.text
            run_id = rr.json()["run_id"]
            events = []
            with httpx.stream("GET", f"{other_url}/runs/{run_id}/events", headers=H, timeout=10) as sr:
                assert sr.status_code == 200, sr.status_code
                for line in sr.iter_lines():
                    if line.startswith("data: "):
                        events.append(json.loads(line[6:]))
                        if events[-1].get("type") in ("done", "error"):
                            break
            assert events and events[0]["type"] == "start" and events[-1]["type"] == "done", events
            steps.append({"step": "sse_cross_replica", "ok": True, "events": [e.get("type") for e in events]})

            # 配额共享租约：两副本共享 tenant_store，max_concurrency=1
            from phonectl.db import open_db
            from services.cloud.tenant_store import TenantStore

            tdb = open_db(str(tmpdir / "smoke-tenant.db"), dsn=args.postgres_dsn, backend="postgres")
            ts = TenantStore(tdb)
            tname = f"smoke-{tag}"
            tenant = ts.create_tenant(tname, max_concurrency=1)
            ts.bind_device(tenant["id"], dev_id)
            key = ts.create_key(tenant["id"], role="operator", scopes=[])["key"]
            HK = {"X-API-Key": key}
            rslow = httpx.post(f"{other_url}/flows/save", headers=HK, json={
                "name": "slow", "flow": {"description": "quota", "steps": ["sleep 1.0"]}}, timeout=5)
            assert rslow.status_code == 200, rslow.text
            q1 = httpx.post(f"{owner_url}/flows/slow/run", headers=HK, json={
                "device_id": dev_id}, timeout=5)
            assert q1.status_code == 200, q1.text
            q2 = httpx.post(f"{other_url}/flows/slow/run", headers=HK, json={
                "device_id": dev_id}, timeout=5)
            assert q2.status_code == 429 and q2.json()["detail"]["code"] == "concurrency_limit_reached", q2.text
            time.sleep(1.2)
            steps.append({"step": "quota_shared_lease_429", "ok": True})

            # 共享配置：flows/groups/ui-templates/schedule(flows=cfg:...) 跨副本
            rut = httpx.post(f"{other_url}/ui-templates", headers=H, json={
                "id": f"smoke-{tag}", "name": "smoke", "html": "<b>x</b>"}, timeout=5)
            assert rut.status_code == 200, rut.text
            gut = httpx.get(f"{owner_url}/ui-templates/smoke-{tag}", headers=H, timeout=5)
            assert gut.status_code == 200 and gut.json()["html"] == "<b>x</b>", gut.text
            rgr = httpx.put(f"{other_url}/groups/smoke-g", headers=H,
                            json={"device_ids": [dev_id]}, timeout=5)
            assert rgr.status_code == 200, rgr.text
            ggr = httpx.get(f"{owner_url}/groups", headers=H, timeout=5).json()
            assert ggr["groups"].get("smoke-g") == [dev_id], ggr
            rsch = httpx.post(f"{owner_url}/schedules", headers=H, json={
                "name": f"smoke-job-{tag}", "kind": "flow", "flow": "demo",
                "flows": str(flow_file), "device_id": dev_id, "cron": "0 * * * *"}, timeout=5)
            assert rsch.status_code == 200, rsch.text
            assert str(rsch.json()["schedule"].get("flows") or "").startswith("cfg:"), rsch.json()
            steps.append({"step": "shared_config_cross_replica", "ok": True})

            # 跨副本共享录制：非 owner 副本 start/status/stop，owner 副本执行设备动作
            other_leaf = "a" if other_url == urls["a"] else "b"
            rr1 = httpx.post(f"{other_url}/record/start", headers=HK, timeout=5)
            assert rr1.status_code == 200, rr1.text
            rr2 = httpx.post(f"{owner_url}/devices/{dev_id}/tap", headers=HK,
                             json={"x": 10, "y": 20, "norm": False}, timeout=5)
            assert rr2.status_code == 200, rr2.text
            rr3 = httpx.get(f"{other_url}/record/status", headers=HK, timeout=5)
            assert rr3.status_code == 200 and rr3.json().get("recording") is True, rr3.text
            assert rr3.json().get("steps") == [{"op": "tapxy 10 20"}], rr3.json()
            rr4 = httpx.post(f"{other_url}/record/stop", headers=HK,
                             json={"name": "smoke-rec"}, timeout=5)
            assert rr4.status_code == 200, rr4.text
            # 录完的 flow 写入共享 flows，owner 副本可见
            rfs = httpx.get(f"{owner_url}/flows", headers=HK, timeout=5)
            assert rfs.status_code == 200, rfs.text
            assert any(f.get("name") == "smoke-rec" for f in rfs.json().get("flows", [])), rfs.json()
            rfg = httpx.get(f"{owner_url}/flows/smoke-rec", headers=HK, timeout=5)
            assert rfg.status_code == 200, rfg.text
            assert rfg.json()["flow"]["steps"] == [{"op": "tapxy 10 20"}], rfg.json()
            steps.append({"step": "recording_cross_replica", "ok": True})
            ts.delete_tenant(tenant["id"]) if hasattr(ts, "delete_tenant") else None
            tdb.close()
        finally:
            resp.close()

        # owner 下线：sticky 网关返回 502（不漂移）
        owner_key = "a" if owner_url == urls["a"] else "b"
        owner_idx = 0 if owner_key == "a" else 1
        try:
            ws.close()
        except Exception:  # noqa: BLE001
            pass
        procs[owner_idx].terminate()
        try:
            procs[owner_idx].wait(timeout=8)
        except Exception:  # noqa: BLE001
            procs[owner_idx].kill()
        time.sleep(2.5)
        gh_post = httpx.get(f"{urls['gw']}/devices/{dev_id}/observe", headers=H, timeout=5)
        assert gh_post.status_code == 502 and "sticky_upstream_unhealthy" in gh_post.text, (gh_post.status_code, gh_post.text)
        steps.append({"step": "owner_down_gateway_502", "ok": True})

        # 重连恢复：清理旧路由 → 经网关重连到存活副本 → 离线期间入队的任务由存活副本恢复执行
        _clear_routes(rcl)
        other_key = "b" if owner_key == "a" else "a"
        r_off = httpx.post(f"{other_url}/queue/tasks", headers=H, json={
            "method": "observe", "device_id": dev_id, "params": {"round": 2}, "timeout_s": 8,
            "max_attempts": 2}, timeout=5)
        assert r_off.status_code == 200, r_off.text
        tid2 = r_off.json()["task"]["id"]
        deadline = time.time() + 10
        while time.time() < deadline:
            gh2 = httpx.get(f"{urls['gw']}/gateway/health", headers=H, timeout=3).json()
            ups_ok = [u for u in (gh2.get("upstreams") or []) if isinstance(u, dict) and u.get("healthy")]
            if len(ups_ok) == 1:
                break
            time.sleep(0.3)
        assert len(ups_ok) == 1, gh2
        ws2 = ws_connect(f"ws://127.0.0.1:{pgw}/agent/v2/ws?token={args.token}", open_timeout=10,
                         close_timeout=2)
        ws2.send(json.dumps(hello))
        assert json.loads(ws2.recv(timeout=10)).get("type") == "hello_ack"
        resp2 = Responder(ws2)
        try:
            done2 = None
            deadline = time.time() + 10
            while time.time() < deadline:
                tj = httpx.get(f"{other_url}/queue/tasks/{tid2}", headers=H, timeout=3).json()
                if tj.get("status") == "done":
                    done2 = tj
                    break
                time.sleep(0.1)
            assert done2 and done2["attempts"] == 1 and resp2.calls.count("observe") == 1, (done2, resp2.calls)
            steps.append({"step": "reconnect_resume_on_surviving_replica", "ok": True, "task_id": tid2,
                          "replica": other_key})
        finally:
            resp2.close()
            try:
                ws2.close()
            except Exception:  # noqa: BLE001
                pass

        m = httpx.get(f"{other_url}/metrics", timeout=3).text
        assert "phonectl_cluster_enabled 1" in m and "phonectl_cluster_replicas" in m, m[:200]
        steps.append({"step": "cluster_metrics", "ok": True})
        ok = True
    except Exception as exc:  # noqa: BLE001
        steps.append({"step": "error", "ok": False, "error": f"{type(exc).__name__}: {exc}"})
    finally:
        for p in procs:
            try:
                p.terminate()
            except Exception:  # noqa: BLE001
                pass
        deadline = time.time() + 8
        for p in procs:
            try:
                p.wait(timeout=max(0.1, deadline - time.time()))
            except Exception:  # noqa: BLE001
                try:
                    p.kill()
                except Exception:  # noqa: BLE001
                    pass
        for fh in logs:
            try:
                fh.close()
            except Exception:  # noqa: BLE001
                pass
    if not ok:
        for name in ("a", "b", "gw"):
            lp = tmpdir / f"{name}.log"
            if lp.is_file():
                tail = lp.read_text(encoding="utf-8", errors="replace")[-1200:]
                steps.append({"log": name, "tail": tail})
    else:
        shutil.rmtree(tmpdir, ignore_errors=True)
    out = {"ok": ok, "gateway": urls["gw"], "steps": steps, "logs_dir": None if ok else str(tmpdir)}
    print(json.dumps(out, ensure_ascii=False, indent=2) if args.json else out)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
