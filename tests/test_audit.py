from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from fastapi.testclient import TestClient

from phonectl.config import Config
from phonectl.devices.pool import DevicePool
from phonectl.perceive.chain import PerceiveChain
from phonectl.perceive.tree import TreePerceiver
from phonectl.server.app import create_app as create_control_app
from phonectl.service import AppState
from services.audit.app import create_app as create_audit_app
from services.audit.store import AuditStore
from services.billing.app import create_app as create_billing_app
from services.cloud.app import create_app as create_cloud_app
from services.cloud.tenant_store import TenantStore
from tests.conftest import FakeDriver


def test_audit_store_record_query_count_and_filters(tmp_path: Path):
    st = AuditStore(tmp_path / "a.db")
    e1 = st.record(service="control", actor_type="tenant", actor_id="t_1", action="http.post",
                   target_type="path", target_id="/devices/x/tap", result="200",
                   detail={"status_code": 200, "key_id": "k1"}, ts=100.0)
    e2 = st.record(service="billing", actor_type="admin", actor_id="billing-admin", action="http.post",
                   target_type="path", target_id="/orders", result="200", detail={}, ts=200.0)
    e3 = st.record(service="control", actor_type="master", actor_id="master", action="http.delete",
                   target_type="path", target_id="/groups/g", result="404", ts=300.0)
    assert [e1["id"], e2["id"], e3["id"]] == [1, 2, 3]
    assert e1["detail"] == {"status_code": 200, "key_id": "k1"} and e1["ts"] == 100.0
    # 默认倒序 + 过滤
    all_rows = st.query()
    assert [r["id"] for r in all_rows] == [3, 2, 1]
    assert [r["id"] for r in st.query(service="control")] == [3, 1]
    assert [r["id"] for r in st.query(actor_type="tenant", actor_id="t_1")] == [1]
    assert [r["id"] for r in st.query(action="http.post", result="200")] == [2, 1]
    assert [r["id"] for r in st.query(target_id="/groups/g")] == [3]
    assert [r["id"] for r in st.query(since=150, until=250)] == [2]
    assert [r["id"] for r in st.query(limit=1, offset=1)] == [2]
    assert st.count() == 3 and st.count(service="control") == 2 and st.count(result="200") == 2
    st.close()


def test_audit_http_service_admin_fail_closed_and_filters(tmp_path: Path):
    db = str(tmp_path / "ha.db")
    c0 = TestClient(create_audit_app(admin_token="", db_path=db))
    assert c0.get("/health").json()["admin_ready"] is False
    assert c0.post("/events", json={"service": "x", "action": "a"}).status_code == 503
    c = TestClient(create_audit_app(admin_token="aud-adm", db_path=db))
    H = {"X-Audit-Admin-Token": "aud-adm"}
    assert c.get("/events").status_code == 401
    assert c.post("/events", json={"service": "x", "action": "a"}).status_code == 401
    r = c.post("/events", headers=H, json={"service": "cloud", "actor_type": "admin", "actor_id": "cloud-admin",
                                           "action": "http.post", "target_id": "/tenants", "result": "200",
                                           "detail": {"status_code": 200}})
    assert r.status_code == 200 and r.json()["event"]["service"] == "cloud"
    c.post("/events", headers=H, json={"service": "billing", "actor_type": "webhook", "action": "http.post",
                                       "target_id": "/payments/webhook", "result": "401"})
    lst = c.get("/events", headers=H).json()
    assert lst["total"] == 2 and [e["service"] for e in lst["events"]] == ["billing", "cloud"]
    filt = c.get("/events", headers=H, params={"service": "cloud", "actor_type": "admin"}).json()
    assert filt["total"] == 1 and filt["events"][0]["target_id"] == "/tenants"
    assert c.get("/events", headers=H, params={"limit": 1, "offset": 1}).json()["events"][0]["service"] == "cloud"


def test_control_plane_mutation_audit_without_tokens(tmp_path: Path):
    ts = TenantStore(tmp_path / "t.db")
    t = ts.create_tenant("审计户")
    tid = t["id"]
    ts.bind_device(tid, "fake-1")
    key = ts.create_key(tid, role="operator", scopes=["devices"])["key"]
    aud = AuditStore(tmp_path / "aud.db")
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path, token="master-tok")
    cfg.ensure_dirs()
    st = AppState(cfg, pool=DevicePool([FakeDriver("fake-1")]), chain=PerceiveChain([TreePerceiver()]))
    st.refresh_devices()
    app = create_control_app(st, "master-tok", tenant_store=ts, audit_store=aud)
    c = TestClient(app)
    # 写操作：租户 tap 成功 / 未授权写 / master 写
    assert c.post("/devices/fake-1/tap", headers={"X-API-Key": key}, json={"x": 0.5, "y": 0.5}).status_code == 200
    assert c.post("/devices/fake-1/tap", json={"x": 0.5, "y": 0.5}).status_code == 401
    assert c.put("/groups/审计组", headers={"X-PhoneCtl-Token": "master-tok"},
                 json={"device_ids": ["fake-1"]}).status_code == 200
    # GET 不记录
    assert c.get("/devices", headers={"X-API-Key": key}).status_code == 200
    rows = aud.query(service="control")
    assert len(rows) == 3
    by_res = {(r["actor_type"], r["action"], r["target_id"], r["result"]) for r in rows}
    assert ("tenant", "http.post", "/devices/fake-1/tap", "200") in by_res
    assert ("anonymous", "http.post", "/devices/fake-1/tap", "401") in by_res
    assert ("master", "http.put", "/groups/审计组", "200") in by_res
    tenant_row = next(r for r in rows if r["actor_type"] == "tenant")
    assert tenant_row["actor_id"] == tid and tenant_row["detail"]["key_id"]
    assert tenant_row["detail"]["role"] == "operator" and tenant_row["detail"]["status_code"] == 200
    # 不记录凭据：整条记录序列化后不含 token 明文
    blob = json.dumps(rows, ensure_ascii=False)
    assert key not in blob and "master-tok" not in blob
    assert "api_key" not in blob and "token" not in blob
    ts.close()
    aud.close()


def test_cloud_and_billing_mutations_audited(tmp_path: Path):
    aud = AuditStore(tmp_path / "aud2.db")
    ts = TenantStore(tmp_path / "t.db")
    t = ts.create_tenant("计费审计")
    key = ts.create_key(t["id"])["key"]
    # cloud：admin 建租户写一条
    cc = TestClient(create_cloud_app(admin_token="cadm", db_path=str(tmp_path / "c.db"), audit_store=aud))
    Hc = {"X-Cloud-Admin-Token": "cadm"}
    tid = cc.post("/tenants", headers=Hc, json={"name": "被审计户"}).json()["tenant"]["id"]
    cc.get("/tenants", headers=Hc)
    rows = aud.query(service="cloud")
    assert len(rows) == 1 and rows[0]["actor_type"] == "admin" and rows[0]["action"] == "http.post"
    assert rows[0]["target_id"] == "/tenants" and rows[0]["result"] == "200"
    # billing：admin 建订单 + 卡密兑换 401 + webhook
    bc = TestClient(create_billing_app(admin_token="badm", billing_db=str(tmp_path / "b.db"),
                                       tenant_store=ts, webhook_secret="wsec", audit_store=aud))
    Hb = {"X-Billing-Admin-Token": "badm"}
    o = bc.post("/orders", headers=Hb, json={"tenant_id": t["id"], "plan_id": "pro"}).json()["order"]
    assert bc.post("/redeem", json={"code": "PC-AAAA-BBBB-CCCC"}).status_code == 401
    import hashlib
    import hmac
    import time

    raw = json.dumps({"order_id": o["order_id"], "status": "failed", "reason": "x"}).encode()
    ts_s = str(int(time.time()))
    sig = hmac.new(b"wsec", (ts_s + ".").encode() + raw, hashlib.sha256).hexdigest()
    assert bc.post("/payments/webhook", content=raw, headers={
        "X-Billing-Timestamp": ts_s, "X-Billing-Signature": sig, "Content-Type": "application/json"}).status_code == 200
    brows = aud.query(service="billing")
    assert len(brows) == 3
    kinds = {(r["actor_type"], r["target_id"], r["result"]) for r in brows}
    assert ("admin", "/orders", "200") in kinds
    assert ("anonymous", "/redeem", "401") in kinds
    assert ("webhook", "/payments/webhook", "200") in kinds
    # 无 admin token 且无 X-API-Key 的写：按 anonymous/t 记录
    assert bc.post("/plans", json={"id": "x"}).status_code == 401
    assert aud.count(service="billing") == 4
    # 全局排序合计
    assert aud.count() == 1 + 4
    ts.close()
    aud.close()


def test_audit_cli_list(tmp_path: Path):
    db = str(tmp_path / "cli-audit.db")
    st = AuditStore(db)
    st.record(service="control", actor_type="tenant", actor_id="t_x", action="http.post",
              target_id="/devices/x/tap", result="200", detail={"status_code": 200}, ts=100.0)
    st.record(service="billing", actor_type="admin", actor_id="billing-admin", action="http.post",
              target_id="/orders", result="200", ts=200.0)
    st.close()
    repo = Path(__file__).resolve().parents[1]

    def run(*args, ok=True):
        r = subprocess.run([sys.executable, "-m", "phonectl", "audit", "list", *args, "--db", db],
                           cwd=str(repo), capture_output=True, text=True, timeout=30)
        if ok:
            assert r.returncode == 0, (args, r.stdout, r.stderr)
        return r

    out = json.loads(run().stdout)
    assert out["total"] == 2 and [e["service"] for e in out["events"]] == ["billing", "control"]
    f = json.loads(run("--service", "control", "--actor-type", "tenant", "--action", "http.post").stdout)
    assert f["total"] == 1 and f["events"][0]["actor_id"] == "t_x"
    assert json.loads(run("--limit", "1").stdout)["events"][0]["service"] == "billing"
    assert run("--service", "nope", ok=True).returncode == 0
