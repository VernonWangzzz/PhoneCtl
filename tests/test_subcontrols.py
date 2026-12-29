"""tests/test_subcontrols.py — 主控-分控桥（注册/心跳/设备池聚合 + 分控 CLI 上报）。"""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from phonectl.cli import main as cli_main
from phonectl.config import Config
from phonectl.devices.pool import DevicePool
from phonectl.perceive.chain import PerceiveChain
from phonectl.perceive.tree import TreePerceiver
from phonectl.server.app import create_app
from phonectl.service import AppState
from phonectl.subcontrols import (SubControlAgent, SubControlClientError, SubControlError,
                                 SubControlStore)
from services.cloud.tenant_store import TenantStore
from tests.conftest import FakeDriver

TOKEN = "sc-tok"


def H():
    return {"X-PhoneCtl-Token": TOKEN}


DEV = {"id": "remote-1", "platform": "android", "name": "Sub Box", "state": "ready", "meta": {"w": 1080}}


def _app(tmp_path: Path, tenant_store=None):
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path, token=TOKEN)
    cfg.ensure_dirs()
    st = AppState(cfg, pool=DevicePool([FakeDriver()]), chain=PerceiveChain([TreePerceiver()]))
    st.refresh_devices()
    return create_app(st, TOKEN, tenant_store=tenant_store), st


# ---------------------------------------------------------------- Store 单测
def test_store_register_heartbeat_offline_and_rotate(tmp_path: Path):
    s = SubControlStore(tmp_path / "sc.db")
    reg = s.register("节点A", "http://10.0.0.2:8840/", [DEV], token="lt", now=100.0)
    sid, secret = reg["id"], reg["secret"]
    assert sid.startswith("sc-") and len(secret) > 20
    assert reg["url"] == "http://10.0.0.2:8840" and reg["status"] == "pending" and reg["token_present"] is True
    assert "secret" not in s.list(now=100.0)[0] and "secret_hash" not in s.list(now=100.0)[0]
    # 库中只存 sha256，不是明文
    with s._lock:
        stored = s._conn.execute("SELECT secret_hash FROM subcontrols WHERE id=?", (sid,)).fetchone()[0]
    assert stored != secret and len(stored) == 64
    # 心跳：错 secret 401 语义；对 secret 上线并更新设备
    with pytest.raises(SubControlError) as e:
        s.heartbeat(sid, "wrong", devices=[DEV], now=101.0)
    assert e.value.code == "unauthorized"
    with pytest.raises(SubControlError) as e2:
        s.heartbeat("nope", secret, now=101.0)
    assert e2.value.code == "not_found"
    hb = s.heartbeat(sid, secret, devices=[DEV, {"id": "remote-2", "platform": "ios", "name": "i"}], now=101.0)
    assert hb["online"] is True and hb["device_count"] == 2 and hb["last_seen"] == 101.0
    # 仅心跳不带 devices：保留旧设备
    hb2 = s.heartbeat(sid, secret, devices=None, now=102.0)
    assert hb2["device_count"] == 2 and hb2["last_seen"] == 102.0
    # 离线判定
    assert s.get(sid, now=140.0, offline_after=45.0)["online"] is True
    off = s.get(sid, now=160.0, offline_after=45.0)
    assert off["online"] is False and off["status"] == "offline"
    # 重注册（同 id）轮换 secret，旧 secret 失效
    devs2 = [DEV, {"id": "remote-2", "platform": "ios", "name": "i"}]
    reg2 = s.register("节点A2", "http://10.0.0.3:8840", devs2, subcontrol_id=sid, now=200.0)
    assert reg2["id"] == sid and reg2["updated_existing"] is True and reg2["secret"] != secret
    with pytest.raises(SubControlError) as e3:
        s.heartbeat(sid, secret, now=201.0)
    assert e3.value.code == "unauthorized"
    assert s.heartbeat(sid, reg2["secret"], now=201.0)["online"] is True
    # 聚合
    rows = s.aggregate_devices([{"id": "fake-1", "platform": "ios", "name": "Local"}], now=201.0)
    assert [(r["id"], r["source"], r["control_id"]) for r in rows] == [
        ("fake-1", "local", "local"), ("remote-1", "subcontrol", sid),
        ("remote-2", "subcontrol", sid)]
    assert all(r["control_online"] is True for r in rows)
    # 校验错误
    for kwargs, code in (({"name": "", "url": "http://a"}, "bad_name"),
                         ({"name": "x", "url": "ftp://a"}, "bad_url"),
                         ({"name": "x", "url": "http://a", "devices": [{"id": "d", "platform": "win95"}]}, "bad_devices"),
                         ({"name": "x", "url": "http://a", "devices": "no"}, "bad_devices")):
        with pytest.raises(SubControlError) as ee:
            s.register(**kwargs)
        assert ee.value.code == code
    assert s.delete(sid) is True and s.delete(sid) is False
    assert s.list(now=201.0) == []
    s.close()


# ---------------------------------------------------------------- HTTP API
def test_subcontrol_http_auth_register_heartbeat_aggregate(tmp_path: Path):
    ts = TenantStore(tmp_path / "t.db")
    t = ts.create_tenant("分控租户")
    ts.bind_device(t["id"], "fake-1")
    key = ts.create_key(t["id"], role="operator", scopes=[])["key"]
    app, _ = _app(tmp_path, tenant_store=ts)
    c = TestClient(app)
    # 鉴权：无 token 401；租户 key 403 master_only；心跳只认 secret（无 bearer 也可）
    assert c.post("/subcontrols", json={"name": "n", "url": "http://x:1"}).status_code == 401
    assert c.post("/subcontrols", headers={"X-API-Key": key},
                  json={"name": "n", "url": "http://x:1"}).status_code == 403
    assert c.get("/subcontrols", headers={"X-API-Key": key}).status_code == 403
    assert c.get("/subcontrols/devices", headers={"X-API-Key": key}).status_code == 403
    # 注册
    r = c.post("/subcontrols", headers=H(),
               json={"name": "分控1", "url": "http://10.0.0.2:8840/", "token": "lt", "devices": [DEV]})
    assert r.status_code == 200, r.text
    reg = r.json()
    sid, secret = reg["id"], reg["secret"]
    assert reg["url"] == "http://10.0.0.2:8840" and reg["status"] == "pending"
    # 无效注册 400
    r_bad = c.post("/subcontrols", headers=H(), json={"name": "x", "url": "not-a-url"})
    assert r_bad.status_code == 400 and "bad_url" in r_bad.json()["detail"]
    r_bad2 = c.post("/subcontrols", headers=H(),
                    json={"name": "x", "url": "http://x:1", "devices": [{"id": "d", "platform": "nope"}]})
    assert r_bad2.status_code == 400 and "bad_devices" in r_bad2.json()["detail"]
    # 心跳（无 bearer，仅 secret）→ 200；错 secret 401；未知 id 404；空 body 也接受
    hb = c.post(f"/subcontrols/{sid}/heartbeat", headers={"X-Subcontrol-Secret": secret},
                json={"devices": [DEV, {"id": "remote-2", "platform": "ios", "name": "i"}]})
    assert hb.status_code == 200 and hb.json()["online"] is True and hb.json()["device_count"] == 2
    assert c.post(f"/subcontrols/{sid}/heartbeat", headers={"X-Subcontrol-Secret": "bad"},
                  json={"devices": []}).status_code == 401
    assert c.post("/subcontrols/nope/heartbeat", headers={"X-Subcontrol-Secret": secret}).status_code == 404
    hb_empty = c.post(f"/subcontrols/{sid}/heartbeat", headers={"X-Subcontrol-Secret": secret})
    assert hb_empty.status_code == 200 and hb_empty.json()["device_count"] == 2
    # 列表
    lst = c.get("/subcontrols", headers=H()).json()
    assert lst["count"] == 1 and lst["items"][0]["status"] == "online" and lst["items"][0]["id"] == sid
    assert "secret" not in lst["items"][0]
    # 聚合设备：local fake-1 + 分控 2 台
    agg = c.get("/subcontrols/devices", headers=H()).json()
    assert agg["count"] == 3
    by_id = {d["id"]: d for d in agg["devices"]}
    assert by_id["fake-1"]["source"] == "local" and by_id["fake-1"]["control_id"] == "local"
    assert by_id["remote-1"]["source"] == "subcontrol" and by_id["remote-1"]["control_id"] == sid
    assert by_id["remote-1"]["control_name"] == "分控1" and by_id["remote-1"]["control_online"] is True
    # 离线判定（把 last_seen 调旧）
    app.state.subcontrols.heartbeat(sid, secret, now=1.0)
    lst2 = c.get("/subcontrols", headers=H()).json()
    assert lst2["items"][0]["online"] is False and lst2["items"][0]["status"] == "offline"
    # 删除
    assert c.delete("/subcontrols/nope", headers=H()).status_code == 404
    assert c.delete(f"/subcontrols/{sid}", headers=H()).json() == {"ok": True, "id": sid}
    assert c.get("/subcontrols", headers=H()).json()["count"] == 0
    ts.close()


# ---------------------------------------------------------------- 分控侧客户端 + CLI（假主控 HTTP 服务）
class _FakeMaster:
    def __init__(self) -> None:
        self.registered: list[dict] = []
        self.heartbeats: list[dict] = []
        self.local_hits: list[str] = []
        self.device_hits: list[dict] = []
        self.flow_calls: list[dict] = []
        self.run_calls: list[dict] = []
        self.cli_batches: list[dict] = []
        self.cli_flows: list[dict] = []
        self.cli_flow_runs: list[dict] = []
        self.secret = "sec-1"
        self.fail_401_once = False
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # noqa: D401
                pass

            def _json(self, code: int, obj) -> None:
                raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _body(self):
                n = int(self.headers.get("Content-Length") or 0)
                return json.loads(self.rfile.read(n).decode("utf-8")) if n else None

            def do_GET(self):
                if self.path == "/devices":
                    outer.local_hits.append(self.headers.get("X-PhoneCtl-Token", ""))
                    self._json(200, [
                        {"id": "local-dev-1", "platform": "android", "name": "Phone", "state": "ready"},
                        {"id": "local-dev-2", "platform": "ios", "name": "iPhone", "state": "busy", "extra": 1},
                    ])
                    return
                if self.path in ("/devices/local-dev-1/observe", "/devices/local-dev-1/screenshot",
                                 "/devices/bad/observe", "/devices/boom/observe"):
                    tok = self.headers.get("X-PhoneCtl-Token", "")
                    outer.device_hits.append({"method": "GET", "path": self.path, "token": tok})
                    if tok != "ltok":
                        self._json(401, {"detail": "missing_or_bad_token"})
                        return
                    if self.path.endswith("/bad/observe"):
                        self._json(404, {"detail": "未知设备: bad"})
                        return
                    if self.path.endswith("/boom/observe"):
                        self._json(500, {"detail": "boom"})
                        return
                    if self.path.endswith("/screenshot"):
                        raw = b"\x89PNG\r\n\x1a\nfakepng"
                        self.send_response(200)
                        self.send_header("Content-Type", "image/png")
                        self.send_header("Content-Length", str(len(raw)))
                        self.end_headers()
                        self.wfile.write(raw)
                        return
                    self._json(200, {"device_id": "local-dev-1", "screen_text": "hello",
                                     "nodes": [], "width": 1080, "height": 2340})
                    return
                self._json(404, {"detail": "not_found"})

            def do_POST(self):
                body = self._body()
                if self.path == "/subcontrols/sc-fake/actions":
                    outer.cli_batches.append({"body": body, "token": self.headers.get("X-PhoneCtl-Token", "")})
                    if self.headers.get("X-PhoneCtl-Token", "") != "mtok":
                        self._json(401, {"detail": "missing_or_bad_token"})
                        return
                    self._json(200, {"ok": True, "total": len((body or {}).get("device_ids") or []),
                                     "succeeded": len((body or {}).get("device_ids") or []), "failed": 0,
                                     "results": []})
                    return
                if self.path == "/subcontrols/sc-fake/flows":
                    outer.cli_flows.append({"body": body, "token": self.headers.get("X-PhoneCtl-Token", "")})
                    if self.headers.get("X-PhoneCtl-Token", "") != "mtok":
                        self._json(401, {"detail": "missing_or_bad_token"})
                        return
                    self._json(200, {"ok": True, "name": (body or {}).get("name")})
                    return
                if self.path == "/subcontrols/sc-fake/flows/demo/run":
                    outer.cli_flow_runs.append({"body": body, "token": self.headers.get("X-PhoneCtl-Token", "")})
                    if self.headers.get("X-PhoneCtl-Token", "") != "mtok":
                        self._json(401, {"detail": "missing_or_bad_token"})
                        return
                    self._json(200, {"ok": True, "result": {"total": len((body or {}).get("device_ids") or [])}})
                    return
                if self.path == "/flows/save":
                    outer.flow_calls.append({"token": self.headers.get("X-PhoneCtl-Token", ""), "body": body})
                    if self.headers.get("X-PhoneCtl-Token", "") != "ltok":
                        self._json(401, {"detail": "missing_or_bad_token"})
                        return
                    self._json(200, {"ok": True, "name": (body or {}).get("name"), "path": "local"})
                    return
                if self.path == "/groups/_subcontrol/run":
                    outer.run_calls.append({"token": self.headers.get("X-PhoneCtl-Token", ""), "body": body})
                    if self.headers.get("X-PhoneCtl-Token", "") != "ltok":
                        self._json(401, {"detail": "missing_or_bad_token"})
                        return
                    self._json(200, {"group": "_subcontrol", "flow": (body or {}).get("flow"),
                                     "total": len((body or {}).get("device_ids") or []), "ok": 1, "failed": 0})
                    return
                if self.path == "/subcontrols":
                    outer.registered.append({"body": body, "token": self.headers.get("X-PhoneCtl-Token", "")})
                    if outer.registered[-1]["token"] != "mtok":
                        self._json(401, {"detail": "unauthorized"})
                        return
                    self._json(200, {"id": "sc-fake", "secret": outer.secret})
                    return
                if self.path.startswith("/subcontrols/") and "/devices/" in self.path and self.path.endswith("/action"):
                    # 模拟主控动作转发端点（给 CLI call 测试用；由真实控制面转发的请求走下面 /devices/...）
                    outer.device_hits.append({"method": "POST", "path": self.path, "body": body,
                                              "token": self.headers.get("X-PhoneCtl-Token", "")})
                    if self.headers.get("X-PhoneCtl-Token", "") != "mtok":
                        self._json(401, {"detail": "missing_or_bad_token"})
                        return
                    if self.path.endswith("/devices/bad/action"):
                        self._json(404, {"detail": "未知设备: bad"})
                        return
                    self._json(200, {"ok": True, "subcontrol_id": "sc-fake", "device_id": "local-dev-1",
                                     "action": (body or {}).get("action"), "result": {"forwarded": body}})
                    return
                if self.path.startswith("/devices/"):
                    tok = self.headers.get("X-PhoneCtl-Token", "")
                    outer.device_hits.append({"method": "POST", "path": self.path, "token": tok, "body": body})
                    if tok != "ltok":
                        self._json(401, {"detail": "missing_or_bad_token"})
                        return
                    if self.path.endswith("/repair?rebuild=true"):
                        self._json(200, {"ok": True, "device_id": "local-dev-1", "rebuild": True})
                        return
                    if "/devices/bad/" in self.path:
                        self._json(404, {"detail": "未知设备: bad"})
                        return
                    self._json(200, {"ok": True, "echo": body})
                    return
                if self.path == "/subcontrols/sc-fake/heartbeat":
                    if outer.fail_401_once or self.headers.get("X-Subcontrol-Secret") != outer.secret:
                        outer.fail_401_once = False
                        self._json(401, {"detail": "unauthorized"})
                        return
                    outer.heartbeats.append(body)
                    self._json(200, {"id": "sc-fake", "online": True})
                    return
                self._json(404, {"detail": "not_found"})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


def test_agent_register_state_file_heartbeat_and_401_reregister(tmp_path: Path):
    m = _FakeMaster()
    try:
        sf = tmp_path / "state.json"
        ag = SubControlAgent(m.url, "mtok", "node-A", m.url, local_token="ltok", state_file=sf, timeout=3)
        res = ag.heartbeat_once()
        assert res["subcontrol_id"] == "sc-fake" and res["devices_sent"] == 2
        assert len(m.registered) == 1 and m.registered[0]["token"] == "mtok"
        assert m.registered[0]["body"]["name"] == "node-A" and m.registered[0]["body"]["url"] == m.url
        assert m.heartbeats[-1]["devices"][0] == {"id": "local-dev-1", "platform": "android",
                                                  "name": "Phone", "state": "ready", "meta": {}}
        assert m.heartbeats[-1]["devices"][1]["id"] == "local-dev-2"  # extra 字段被裁剪
        assert m.local_hits == ["ltok"]
        st = json.loads(sf.read_text(encoding="utf-8"))
        assert st["id"] == "sc-fake" and st["secret"] == "sec-1"
        # 第二次（无 master token）：用 state 里的 id/secret 直接心跳，不重新注册
        ag2 = SubControlAgent(m.url, "", "node-A", m.url, local_token="ltok", state_file=sf, timeout=3)
        ag2.heartbeat_once()
        assert len(m.registered) == 1 and len(m.heartbeats) == 2
        # secret 被主控拒绝（401）+ 有 master token → 自动重注册（沿用旧 id）并重发心跳
        m.secret = "sec-2"
        m.fail_401_once = True
        ag3 = SubControlAgent(m.url, "mtok", "node-A", m.url, local_token="ltok", state_file=sf, timeout=3)
        res3 = ag3.heartbeat_once()
        assert res3["subcontrol_id"] == "sc-fake" and len(m.registered) == 2
        assert m.registered[1]["body"].get("subcontrol_id") == "sc-fake"
        assert len(m.heartbeats) == 3
        assert json.loads(sf.read_text(encoding="utf-8"))["secret"] == "sec-2"
        # 无 master token 且 secret 失效 → 抛错
        m.secret = "sec-3"
        with pytest.raises(SubControlClientError):
            SubControlAgent(m.url, "", "node-A", m.url, state_file=sf, timeout=3).heartbeat_once()
    finally:
        m.close()


def test_subcontrol_cli_once_state_and_errors(tmp_path: Path, capsys, monkeypatch):
    monkeypatch.setenv("PHONECTL_DATA", str(tmp_path / "data"))
    m = _FakeMaster()
    try:
        sf = tmp_path / "cli-state.json"
        rc = cli_main(["subcontrol", "run", "--master-url", m.url, "--master-token", "mtok",
                       "--name", "node-cli", "--url", m.url, "--local-token", "ltok",
                       "--state-file", str(sf), "--once", "--json"])
        out = json.loads(capsys.readouterr().out)
        assert rc == 0 and out["subcontrol_id"] == "sc-fake" and out["devices_sent"] == 2
        assert out["heartbeat"]["online"] is True
        assert sf.is_file()
        # 文字输出 + 第二次走 state 不重新注册
        rc2 = cli_main(["subcontrol", "run", "--master-url", m.url, "--name", "node-cli",
                        "--url", m.url, "--state-file", str(sf), "--once"])
        cap = capsys.readouterr()
        assert rc2 == 0 and "✔ 心跳 ok id=sc-fake devices=2" in cap.out
        assert len(m.registered) == 1
        # 缺 --master-url → rc 2；子命令缺失 → rc 2
        rc3 = cli_main(["subcontrol", "run", "--once"])
        assert rc3 == 2 and "master-url" in capsys.readouterr().err
        rc4 = cli_main(["subcontrol"])
        assert rc4 == 2 and "用法" in capsys.readouterr().err
        # 主控拒绝注册（错 master token）→ rc 1
        sf2 = tmp_path / "bad-state.json"
        rc5 = cli_main(["subcontrol", "run", "--master-url", m.url, "--master-token", "wrong",
                        "--name", "node-cli", "--url", m.url, "--state-file", str(sf2), "--once"])
        cap5 = capsys.readouterr()
        assert rc5 == 1 and "HTTP 401" in cap5.err and not sf2.exists()
    finally:
        m.close()


def test_subcontrol_action_forwarding_http_and_cli(tmp_path: Path, capsys, monkeypatch):
    monkeypatch.setenv("PHONECTL_DATA", str(tmp_path / "data"))
    m = _FakeMaster()
    try:
        ts = TenantStore(tmp_path / "t2.db")
        t = ts.create_tenant("转发租户")
        key = ts.create_key(t["id"], role="operator", scopes=[])["key"]
        app, _ = _app(tmp_path, tenant_store=ts)
        c = TestClient(app)
        reg = c.post("/subcontrols", headers=H(),
                     json={"name": "分控F", "url": m.url, "token": "ltok", "devices": [DEV]}).json()
        sid = reg["id"]
        # observe 转发：带注册时保存的 token 访问分控
        r = c.post(f"/subcontrols/{sid}/devices/local-dev-1/action", headers=H(), json={"action": "observe"})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["ok"] is True and body["subcontrol_id"] == sid and body["device_id"] == "local-dev-1"
        assert body["result"]["screen_text"] == "hello" and body["result"]["width"] == 1080
        assert m.device_hits[-1] == {"method": "GET", "path": "/devices/local-dev-1/observe", "token": "ltok"}
        # tap 转发 POST body 原样
        r2 = c.post(f"/subcontrols/{sid}/devices/local-dev-1/action", headers=H(),
                    json={"action": "tap", "params": {"x": 0.5, "y": 0.25, "norm": True}})
        assert r2.status_code == 200 and r2.json()["result"]["echo"] == {"x": 0.5, "y": 0.25, "norm": True}
        assert m.device_hits[-1]["path"] == "/devices/local-dev-1/tap"
        # repair：params.rebuild 变成 query 参数
        r3 = c.post(f"/subcontrols/{sid}/devices/local-dev-1/action", headers=H(),
                    json={"action": "repair", "params": {"rebuild": True}})
        assert r3.status_code == 200 and r3.json()["result"]["rebuild"] is True
        assert m.device_hits[-1]["path"] == "/devices/local-dev-1/repair?rebuild=true"
        # screenshot 二进制透传
        r4 = c.post(f"/subcontrols/{sid}/devices/local-dev-1/action", headers=H(), json={"action": "screenshot"})
        assert r4.status_code == 200 and r4.headers["content-type"].startswith("image/png")
        assert r4.content.startswith(b"\x89PNG")
        # 未知动作 400；未知分控 404；上游 404 透传；上游 500 → 502；不可达 → 502
        assert c.post(f"/subcontrols/{sid}/devices/local-dev-1/action", headers=H(),
                      json={"action": "rm-rf"}).status_code == 400
        assert c.post("/subcontrols/nope/devices/local-dev-1/action", headers=H(),
                      json={"action": "observe"}).status_code == 404
        r404 = c.post(f"/subcontrols/{sid}/devices/bad/action", headers=H(), json={"action": "observe"})
        assert r404.status_code == 404 and r404.json()["detail"] == "未知设备: bad"
        r500 = c.post(f"/subcontrols/{sid}/devices/boom/action", headers=H(), json={"action": "observe"})
        assert r500.status_code == 502 and "subcontrol_http_500" in r500.json()["detail"]
        sid2 = c.post("/subcontrols", headers=H(),
                      json={"name": "死分控", "url": "http://127.0.0.1:1", "token": ""}).json()["id"]
        r502 = c.post(f"/subcontrols/{sid2}/devices/x/action", headers=H(), json={"action": "observe"})
        assert r502.status_code == 502 and "subcontrol_unreachable" in r502.json()["detail"]
        # 租户 key 不能转发（master_only）
        assert c.post(f"/subcontrols/{sid}/devices/local-dev-1/action", headers={"X-API-Key": key},
                      json={"action": "observe"}).status_code == 403
        # CLI call：成功打印 JSON；404 返回 rc1；坏 --params/缺 url rc2
        rc = cli_main(["subcontrol", "call", "--master-url", m.url, "--master-token", "mtok",
                       "--id", "sc-fake", "--device", "local-dev-1", "--action", "tap",
                       "--params", '{"x": 0.1, "y": 0.2}', "--json"])
        out = json.loads(capsys.readouterr().out)
        assert rc == 0 and out["ok"] is True and out["result"]["forwarded"]["params"] == {"x": 0.1, "y": 0.2}
        rc2 = cli_main(["subcontrol", "call", "--master-url", m.url, "--master-token", "mtok",
                        "--id", "sc-fake", "--device", "bad", "--action", "observe"])
        cap2 = capsys.readouterr()
        assert rc2 == 1 and "未知设备: bad" in cap2.err
        assert cli_main(["subcontrol", "call", "--master-url", m.url, "--id", "sc-fake",
                         "--device", "d", "--action", "observe", "--params", "[1]"]) == 2
        assert "JSON 对象" in capsys.readouterr().err
        ts.close()
    finally:
        m.close()


def test_subcontrol_batch_actions_and_flow_push_run(tmp_path: Path):
    m = _FakeMaster()
    try:
        ts = TenantStore(tmp_path / "t3.db")
        t = ts.create_tenant("批量租户")
        key = ts.create_key(t["id"], role="operator", scopes=[])["key"]
        app, _ = _app(tmp_path, tenant_store=ts)
        c = TestClient(app)
        reg = c.post("/subcontrols", headers=H(),
                     json={"name": "分控B", "url": m.url, "token": "ltok", "devices": [DEV]}).json()
        sid = reg["id"]
        # 批量 tap：2 台成功
        r = c.post(f"/subcontrols/{sid}/actions", headers=H(),
                   json={"device_ids": ["local-dev-1", "local-dev-2"], "action": "tap",
                         "params": {"x": 0.1, "y": 0.2}, "max_workers": 2})
        assert r.status_code == 200, r.text
        j = r.json()
        assert j["ok"] is True and j["total"] == 2 and j["succeeded"] == 2 and j["failed"] == 0
        assert [x["device_id"] for x in j["results"]] == ["local-dev-1", "local-dev-2"]
        assert all(x["result"]["echo"] == {"x": 0.1, "y": 0.2} for x in j["results"])
        assert any(h["path"] == "/devices/local-dev-1/tap" and h["token"] == "ltok" for h in m.device_hits)
        # 部分失败不中断：bad 设备 404 透传在结果里
        r2 = c.post(f"/subcontrols/{sid}/actions", headers=H(),
                    json={"device_ids": ["local-dev-1", "bad"], "action": "tap", "params": {"x": 1, "y": 2}})
        j2 = r2.json()
        assert j2["ok"] is False and j2["succeeded"] == 1 and j2["failed"] == 1
        bad = [x for x in j2["results"] if x["device_id"] == "bad"][0]
        assert bad["ok"] is False and bad["status"] == 404 and "未知设备" in str(bad["error"])
        # screenshot 批量返回 base64
        r3 = c.post(f"/subcontrols/{sid}/actions", headers=H(),
                    json={"device_ids": ["local-dev-1"], "action": "screenshot"})
        shot = r3.json()["results"][0]
        assert shot["ok"] is True and shot["content_type"].startswith("image/png")
        # 校验：未知动作 400、未知分控 404、租户 403
        assert c.post(f"/subcontrols/{sid}/actions", headers=H(),
                      json={"device_ids": ["d"], "action": "rm-rf"}).status_code == 400
        assert c.post("/subcontrols/nope/actions", headers=H(),
                      json={"device_ids": ["d"], "action": "tap"}).status_code == 404
        assert c.post(f"/subcontrols/{sid}/actions", headers={"X-API-Key": key},
                      json={"device_ids": ["d"], "action": "tap"}).status_code == 403
        # 流程下发：校验 → 转发 /flows/save
        rf = c.post(f"/subcontrols/{sid}/flows", headers=H(),
                    json={"name": "demo", "flow": {"description": "d", "steps": ["log hi"]}})
        assert rf.status_code == 200, rf.text
        assert rf.json()["ok"] is True and rf.json()["name"] == "demo"
        call = m.flow_calls[-1]
        assert call["token"] == "ltok"
        assert call["body"] == {"name": "demo", "flow": {"description": "d", "steps": ["log hi"]}}
        assert c.post(f"/subcontrols/{sid}/flows", headers=H(),
                      json={"name": "bad", "flow": {"steps": []}}).status_code == 400
        assert c.post(f"/subcontrols/{sid}/flows", headers=H(), json={"flow": {"steps": ["log hi"]}}).status_code == 400
        assert c.post(f"/subcontrols/{sid}/flows", headers={"X-API-Key": key},
                      json={"name": "demo", "flow": {"steps": ["log hi"]}}).status_code == 403
        # 批量运行流程：转发 /groups/_subcontrol/run
        rr = c.post(f"/subcontrols/{sid}/flows/demo/run", headers=H(),
                    json={"device_ids": ["local-dev-1", "local-dev-2"], "vars": {"a": "b"}})
        assert rr.status_code == 200, rr.text
        assert rr.json()["ok"] is True and rr.json()["result"]["total"] == 2
        rc_ = m.run_calls[-1]
        assert rc_["token"] == "ltok" and rc_["body"]["flow"] == "demo"
        assert rc_["body"]["device_ids"] == ["local-dev-1", "local-dev-2"]
        assert rc_["body"]["vars"] == {"a": "b"}
        # 不可达分控 → 502（流程运行）
        sid2 = c.post("/subcontrols", headers=H(),
                      json={"name": "死分控2", "url": "http://127.0.0.1:1"}).json()["id"]
        rdead = c.post(f"/subcontrols/{sid2}/flows/demo/run", headers=H(),
                       json={"device_ids": ["d"]})
        assert rdead.status_code == 502 and "subcontrol_unreachable" in rdead.json()["detail"]
        ts.close()
    finally:
        m.close()


def test_subcontrol_cli_batch_push_flow_and_flow_run(tmp_path: Path, capsys):
    m = _FakeMaster()
    try:
        # batch
        rc = cli_main(["subcontrol", "batch", "--master-url", m.url, "--master-token", "mtok",
                       "--id", "sc-fake", "--devices", "d1,d2,d1", "--action", "tap",
                       "--params", '{"x":1,"y":2}', "--jitter-ms", "10", "--max-workers", "2", "--json"])
        out = json.loads(capsys.readouterr().out)
        assert rc == 0 and out["succeeded"] == 2
        cb = m.cli_batches[-1]
        assert cb["token"] == "mtok" and cb["body"]["device_ids"] == ["d1", "d2"]
        assert cb["body"]["action"] == "tap" and cb["body"]["params"] == {"x": 1, "y": 2}
        assert cb["body"]["jitter_ms"] == 10 and cb["body"]["max_workers"] == 2
        # 缺 --devices / 坏 params → rc2
        assert cli_main(["subcontrol", "batch", "--master-url", m.url, "--master-token", "mtok",
                         "--id", "sc-fake", "--action", "tap"]) == 2
        capsys.readouterr()
        assert cli_main(["subcontrol", "batch", "--master-url", m.url, "--master-token", "mtok",
                         "--id", "sc-fake", "--devices", "d1", "--action", "tap", "--params", "[1]"]) == 2
        capsys.readouterr()
        # push-flow
        fp = tmp_path / "demo.json"
        fp.write_text(json.dumps({"description": "d", "steps": ["log hi"]}), encoding="utf-8")
        rc2 = cli_main(["subcontrol", "push-flow", "--master-url", m.url, "--master-token", "mtok",
                        "--id", "sc-fake", "--file", str(fp), "--name", "demo", "--json"])
        out2 = json.loads(capsys.readouterr().out)
        assert rc2 == 0 and out2["name"] == "demo"
        assert m.cli_flows[-1]["body"] == {"name": "demo", "flow": {"description": "d", "steps": ["log hi"]}}
        # 缺文件 → rc2
        assert cli_main(["subcontrol", "push-flow", "--master-url", m.url, "--master-token", "mtok",
                         "--id", "sc-fake", "--file", str(tmp_path / "nope.json")]) == 2
        capsys.readouterr()
        # flow-run
        rc3 = cli_main(["subcontrol", "flow-run", "--master-url", m.url, "--master-token", "mtok",
                        "--id", "sc-fake", "--flow", "demo", "--devices", "d1,d2",
                        "--var", "a=1", "--var", "b=x=y", "--jitter-ms", "5", "--max-workers", "3", "--json"])
        out3 = json.loads(capsys.readouterr().out)
        assert rc3 == 0 and out3["ok"] is True
        cf = m.cli_flow_runs[-1]["body"]
        assert cf["device_ids"] == ["d1", "d2"] and cf["vars"] == {"a": "1", "b": "x=y"}
        assert cf["jitter_ms"] == 5 and cf["max_workers"] == 3
        # 坏 --var → rc2
        assert cli_main(["subcontrol", "flow-run", "--master-url", m.url, "--master-token", "mtok",
                         "--id", "sc-fake", "--flow", "demo", "--devices", "d1", "--var", "bad"]) == 2
    finally:
        m.close()
