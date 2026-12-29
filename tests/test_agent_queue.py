"""tests/test_agent_queue.py — 持久 Agent 任务队列（断点续跑）+ sticky 设备绑定。"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from phonectl.agents.queue import QueueError, TaskQueue, process_queue_once
from phonectl.config import Config
from phonectl.devices.pool import DevicePool
from phonectl.perceive.chain import PerceiveChain
from phonectl.perceive.tree import TreePerceiver
from phonectl.server.app import create_app
from phonectl.service import AppState
from services.cloud.tenant_store import TenantStore
from tests.conftest import FakeDriver

TOKEN = "queue-tok"


def H():
    return {"X-PhoneCtl-Token": TOKEN}


def _app(tmp_path: Path, tenant_store=None):
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path, token=TOKEN)
    cfg.ensure_dirs()
    st = AppState(cfg, pool=DevicePool([FakeDriver()]), chain=PerceiveChain([TreePerceiver()]))
    st.refresh_devices()
    return create_app(st, TOKEN, tenant_store=tenant_store), st


def _hello(agent_id="and-1", device_id="dev-1"):
    return {
        "type": "hello", "agent_id": agent_id, "name": "Android box", "version": "0.1.0",
        "devices": [{"id": device_id, "platform": "android", "name": "SM S931U", "width": 1080,
                     "height": 2340, "modes": ["accessibility"], "capabilities": ["node"]}],
        "capabilities": ["stream.h264"], "js_runtime": "rhino",
    }


def _wait(pred, timeout=5.0, interval=0.03):
    t0 = time.time()
    last = None
    while time.time() - t0 < timeout:
        last = pred()
        if last:
            return last
        time.sleep(interval)
    raise AssertionError(f"等待超时（最后结果: {last!r}）")


def _wait_task(c, tid, pred, timeout=5.0):
    def _check():
        r = c.get(f"/queue/tasks/{tid}", headers=H())
        if r.status_code == 200 and pred(r.json()):
            return r.json()
        return None
    return _wait(_check, timeout=timeout)


# ---------------------------------------------------------------- TaskQueue 单元
def test_task_queue_enqueue_validation_bindings_and_delay(tmp_path: Path):
    q = TaskQueue(tmp_path / "q.db")
    with pytest.raises(QueueError) as e:
        q.enqueue(method="", agent_id="a")
    assert e.value.code == "bad_method"
    with pytest.raises(QueueError) as e:
        q.enqueue(method="m", timeout_s=0.1, agent_id="a")
    assert e.value.code == "bad_timeout"
    with pytest.raises(QueueError) as e:
        q.enqueue(method="m", max_attempts=99, agent_id="a")
    assert e.value.code == "bad_max_attempts"
    with pytest.raises(QueueError) as e:
        q.enqueue(method="m", device_id="dev-x")
    assert e.value.code == "agent_unresolved"
    # sticky 绑定解析
    q.bind_device("dev-1", "and-1", ts=10)
    assert q.resolve_device_agent("dev-1") == "and-1"
    q.bind_device("dev-1", "and-2", ts=20)
    assert q.resolve_device_agent("dev-1") == "and-2"
    b = q.list_bindings()
    assert len(b) == 1 and b[0]["device_id"] == "dev-1" and b[0]["agent_id"] == "and-2" and b[0]["last_seen"] == 20
    # 通过 device_id 入队 → 解析到 sticky agent
    t = q.enqueue(method="list_devices", device_id="dev-1", now=100)
    assert t["agent_id"] == "and-2" and t["device_id"] == "dev-1" and t["status"] == "pending"
    assert t["params"] == {} and t["attempts"] == 0 and t["max_attempts"] == 3
    # 同时给 agent_id + device_id → 刷新 sticky 绑定
    t2 = q.enqueue(method="tap_text", agent_id="and-9", device_id="dev-9", params={"target": "设置"}, now=101)
    assert q.resolve_device_agent("dev-9") == "and-9"
    assert t2["params"] == {"target": "设置"}
    # 延迟任务：not_before 之前领不到
    td = q.enqueue(method="x", agent_id="and-2", delay_s=50, now=100)
    assert q.claim_next(now=120)["id"] == t["id"]  # 只领到最早的 t（t2 创建于 and-9 也在 101 到期? t2 更早? t 在 100）
    q2 = TaskQueue(tmp_path / "q2.db")
    q2.enqueue(method="m", agent_id="a", delay_s=100, now=1000)
    assert q2.claim_next(now=1050) is None
    claimed = q2.claim_next(now=1100)
    assert claimed and claimed["status"] == "running" and claimed["attempts"] == 1
    # 在线 agent 过滤
    q3 = TaskQueue(tmp_path / "q3.db")
    q3.enqueue(method="m1", agent_id="a1")
    q3.enqueue(method="m2", agent_id="a2")
    assert q3.claim_next(online_agents=set()) is None
    c2 = q3.claim_next(online_agents={"a2"})
    assert c2["method"] == "m2" and q3.claim_next(online_agents={"a2"}) is None
    # stats
    st = q3.stats()
    assert st["running"] == 1 and st["pending"] == 1
    q.close(); q2.close(); q3.close()


def test_task_queue_transitions_cancel_retry_requeue_and_recover(tmp_path: Path):
    q = TaskQueue(tmp_path / "q.db")
    t = q.enqueue(method="m", agent_id="a", max_attempts=3)
    # cancel pending → ok；再 cancel 409 语义（bad_state）
    c = q.cancel(t["id"])
    assert c["status"] == "cancelled" and c["finished_at"]
    with pytest.raises(QueueError) as e:
        q.cancel(t["id"])
    assert e.value.code == "bad_state"
    with pytest.raises(QueueError) as e:
        q.cancel("nope")
    assert e.value.code == "not_found"
    # retry cancelled → pending 且 attempts 归零
    r = q.retry(t["id"])
    assert r["status"] == "pending" and r["attempts"] == 0 and r["finished_at"] is None
    with pytest.raises(QueueError) as e:
        q.retry(t["id"])
    assert e.value.code == "bad_state"
    # running 不能 cancel
    claimed = q.claim_next()
    assert claimed and claimed["id"] == t["id"] and claimed["attempts"] == 1
    with pytest.raises(QueueError) as e:
        q.cancel(t["id"])
    assert e.value.code == "bad_state"
    # requeue 退避（attempts=1 → delay 1s；再 attempts=2 → delay 2s）
    assert q.requeue_after_failure(t["id"], error="offline", error_code="offline", now=1000) == "pending"
    back = q.get(t["id"])
    assert back["status"] == "pending" and back["not_before"] == 1001 and back["error_code"] == "offline"
    assert q.claim_next(now=1000) is None
    claimed2 = q.claim_next(now=1001)
    assert claimed2["attempts"] == 2
    assert q.requeue_after_failure(t["id"], error="timeout", error_code="timeout", now=2000) == "pending"
    assert q.get(t["id"])["not_before"] == 2002
    claimed3 = q.claim_next(now=2002)
    assert claimed3["attempts"] == 3
    # 达到 max_attempts → failed
    assert q.requeue_after_failure(t["id"], error="timeout", error_code="timeout", now=3000) == "failed"
    fin = q.get(t["id"])
    assert fin["status"] == "failed" and fin["error"] == "timeout" and fin["error_code"] == "timeout"
    # 结果/失败写入
    t2 = q.enqueue(method="m2", agent_id="a")
    q.claim_next()
    q.finish_done(t2["id"], {"x": 1})
    done = q.get(t2["id"])
    assert done["status"] == "done" and done["result"] == {"x": 1}
    t3 = q.enqueue(method="m3", agent_id="a")
    q.finish_failed(t3["id"], error="boom", error_code="bad_request")
    assert q.get(t3["id"])["status"] == "failed"
    # 进程重启：running → pending（error_code=interrupted）
    t4 = q.enqueue(method="m4", agent_id="a")
    q.claim_next()
    assert q.recover_running() == 1
    rec = q.get(t4["id"])
    assert rec["status"] == "pending" and rec["error_code"] == "interrupted" and rec["attempts"] == 1
    q.close()


# ---------------------------------------------------------------- HTTP + Worker 集成
def test_queue_http_auth_master_only_and_unknown_task(tmp_path: Path):
    ts = TenantStore(tmp_path / "t.db")
    t = ts.create_tenant("队列户")
    ts.bind_device(t["id"], "fake-1")
    key = ts.create_key(t["id"], role="operator", scopes=[])["key"]
    app, _ = _app(tmp_path, tenant_store=ts)
    c = TestClient(app)
    assert c.get("/queue/tasks").status_code == 401
    assert c.post("/queue/tasks", json={"method": "m", "agent_id": "a"}).status_code == 401
    # 租户 key 不能操作队列（master_only）
    assert c.get("/queue/tasks", headers={"X-API-Key": key}).status_code == 403
    assert c.post("/queue/tasks", headers={"X-API-Key": key}, json={"method": "m", "agent_id": "a"}).status_code == 403
    assert c.get("/queue/bindings", headers={"X-API-Key": key}).status_code == 403
    # 参数校验/无法解析 agent/404
    assert c.post("/queue/tasks", headers=H(), json={"agent_id": "a"}).status_code == 422  # 缺 method
    r = c.post("/queue/tasks", headers=H(), json={"method": "m", "device_id": "unknown-dev"})
    assert r.status_code == 400 and r.json()["detail"] == "agent_unresolved"
    assert c.get("/queue/tasks/nope", headers=H()).status_code == 404
    assert c.post("/queue/tasks/nope/cancel", headers=H()).status_code == 404
    assert c.post("/queue/tasks/nope/retry", headers=H()).status_code == 404
    r = c.get("/queue/tasks", headers=H())
    assert r.status_code == 200 and r.json()["total"] == 0 and r.json()["stats"]["pending"] == 0
    ts.close()


def test_queue_sticky_binding_offline_enqueue_resumes_on_reconnect(tmp_path: Path):
    app, _ = _app(tmp_path)
    with TestClient(app) as c:
        # 首次上线：登记 sticky 绑定
        with c.websocket_connect(f"/agent/v2/ws?token={TOKEN}") as ws:
            ws.send_text(json.dumps(_hello()))
            assert ws.receive_json()["type"] == "hello_ack"
            b = c.get("/queue/bindings", headers=H()).json()["bindings"]
            assert b and b[0]["device_id"] == "dev-1" and b[0]["agent_id"] == "and-1"
        _wait(lambda: c.get("/agents", headers=H()).json()["agents"] == [])
        # 离线状态下用 device_id 入队 → 通过 sticky 绑定解析，任务等待不丢
        r = c.post("/queue/tasks", headers=H(), json={
            "method": "list_devices", "device_id": "dev-1", "params": {"k": "v"},
            "timeout_s": 5, "max_attempts": 2,
        })
        assert r.status_code == 200
        task = r.json()["task"]
        assert task["agent_id"] == "and-1" and task["status"] == "pending" and task["device_id"] == "dev-1"
        tid = task["id"]
        time.sleep(0.15)  # worker 在线但 agent 离线 → 不应推进
        assert c.get(f"/queue/tasks/{tid}", headers=H()).json()["status"] == "pending"
        # Agent 重连 → worker 立即恢复派发（断点续跑）
        with c.websocket_connect(f"/agent/v2/ws?token={TOKEN}") as ws:
            ws.send_text(json.dumps(_hello()))
            assert ws.receive_json()["type"] == "hello_ack"
            call = ws.receive_json()
            assert call["type"] == "call" and call["method"] == "list_devices"
            assert call["params"] == {"k": "v"}
            ws.send_text(json.dumps({"type": "result", "id": call["id"], "ok": True,
                                     "data": {"devices": [{"id": "dev-1"}]}}))
            done = _wait_task(c, tid, lambda t: t["status"] == "done")
            assert done["result"] == {"devices": [{"id": "dev-1"}]}
            assert done["attempts"] == 1 and done["error"] == ""
        # 列表/过滤/统计
        lst = c.get("/queue/tasks?status=done", headers=H()).json()
        assert lst["total"] == 1 and lst["tasks"][0]["id"] == tid and lst["stats"]["done"] == 1
        assert c.get("/queue/tasks?status=bad", headers=H()).status_code == 400


def test_queue_business_error_no_retry_and_timeout_exhausts(tmp_path: Path):
    app, _ = _app(tmp_path)
    with TestClient(app) as c:
        with c.websocket_connect(f"/agent/v2/ws?token={TOKEN}") as ws:
            ws.send_text(json.dumps(_hello()))
            assert ws.receive_json()["type"] == "hello_ack"
            # 1) 业务错误（ok=false）→ 直接 failed，不重试（即使 max_attempts=3）
            r = c.post("/queue/tasks", headers=H(), json={
                "method": "tap_text", "agent_id": "and-1", "params": {"target": "不存在"},
                "timeout_s": 3, "max_attempts": 3})
            tid = r.json()["task"]["id"]
            call = ws.receive_json()
            assert call["method"] == "tap_text"
            ws.send_text(json.dumps({"type": "result", "id": call["id"], "ok": False,
                                     "error": {"code": "not_found", "message": "未找到目标文本"}}))
            failed = _wait_task(c, tid, lambda t: t["status"] == "failed")
            assert failed["error_code"] == "not_found" and failed["attempts"] == 1
            assert "未找到目标文本" in failed["error"]
            # retry 后重新派发并成功
            rr = c.post(f"/queue/tasks/{tid}/retry", headers=H())
            assert rr.status_code == 200 and rr.json()["task"]["status"] == "pending"
            assert rr.json()["task"]["attempts"] == 0
            call2 = ws.receive_json()
            assert call2["method"] == "tap_text"
            ws.send_text(json.dumps({"type": "result", "id": call2["id"], "ok": True, "data": {"tapped": True}}))
            done = _wait_task(c, tid, lambda t: t["status"] == "done")
            assert done["result"] == {"tapped": True}
            # 2) 超时且 max_attempts=1 → failed(timeout)
            r2 = c.post("/queue/tasks", headers=H(), json={
                "method": "screenshot", "agent_id": "and-1", "timeout_s": 0.5, "max_attempts": 1})
            tid2 = r2.json()["task"]["id"]
            call3 = ws.receive_json()
            assert call3["method"] == "screenshot"
            # 不回复 → 超时
            tmo = _wait_task(c, tid2, lambda t: t["status"] == "failed", timeout=5.0)
            assert tmo["error_code"] == "timeout" and tmo["attempts"] == 1
        # 队列取消：离线任务可取消，取消后重试
        r3 = c.post("/queue/tasks", headers=H(), json={"method": "m", "agent_id": "offline-agent"})
        tid3 = r3.json()["task"]["id"]
        cr = c.post(f"/queue/tasks/{tid3}/cancel", headers=H())
        assert cr.status_code == 200 and cr.json()["task"]["status"] == "cancelled"
        assert c.post(f"/queue/tasks/{tid3}/cancel", headers=H()).status_code == 409


def test_queue_restart_recovers_interrupted_running_task(tmp_path: Path):
    # 模拟上一个进程崩溃：任务被 claim 成 running 后进程消失
    q = TaskQueue(tmp_path / "agent_queue.db")
    t = q.enqueue(method="list_devices", agent_id="and-1", device_id="dev-1", max_attempts=3)
    claimed = q.claim_next()
    assert claimed["id"] == t["id"] and claimed["status"] == "running" and claimed["attempts"] == 1
    q.close()
    # 新进程启动同一 data_root → recover_running 把 running 拉回 pending，Agent 重连后继续跑完
    app, _ = _app(tmp_path)
    with TestClient(app) as c:
        # 启动时已恢复
        task = c.get(f"/queue/tasks/{t['id']}", headers=H()).json()
        assert task["status"] == "pending" and task["error_code"] == "interrupted" and task["attempts"] == 1
        with c.websocket_connect(f"/agent/v2/ws?token={TOKEN}") as ws:
            ws.send_text(json.dumps(_hello()))
            assert ws.receive_json()["type"] == "hello_ack"
            call = ws.receive_json()
            assert call["method"] == "list_devices"
            ws.send_text(json.dumps({"type": "result", "id": call["id"], "ok": True, "data": [{"id": "dev-1"}]}))
            done = _wait_task(c, t["id"], lambda x: x["status"] == "done")
            assert done["result"] == [{"id": "dev-1"}] and done["attempts"] == 2


def test_process_queue_once_batches_and_skips_offline(tmp_path: Path):
    q = TaskQueue(tmp_path / "q.db")
    q.enqueue(method="m", agent_id="offline")
    q.enqueue(method="m", agent_id="online")
    from phonectl.agents.registry import AgentRegistry

    reg = AgentRegistry()
    # 没有在线会话 → list_agents 为空 → 不领取（离线 agent 的任务保持 pending）
    import asyncio

    assert asyncio.run(process_queue_once(q, reg)) == []
    assert q.stats()["pending"] == 2
    q.close()
