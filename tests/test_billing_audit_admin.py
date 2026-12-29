from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from services.audit.app import create_app as create_audit_app
from services.billing.app import create_app as create_billing_app
from services.cloud.tenant_store import TenantStore

ROOT = Path(__file__).resolve().parents[1]


def _js_check(html: str):
    scripts = re.findall(r"<script>(.*?)</script>", html, re.S)
    assert scripts
    node = shutil.which("node")
    if not node:
        pytest.skip("node 不可用")
    for js in scripts:
        r = subprocess.run([node, "--check"], input=js, capture_output=True, text=True, timeout=20)
        assert r.returncode == 0, r.stderr


def test_billing_admin_page_and_contract(tmp_path: Path):
    tstore = TenantStore(tmp_path / "tenants.db")
    t = tstore.create_tenant("ui-billing", plan="pro")
    app = create_billing_app(admin_token="btok", billing_db=str(tmp_path / "billing.db"),
                             tenant_store=tstore, webhook_secret="wh")
    c = TestClient(app)
    r = c.get("/", follow_redirects=False)
    assert r.status_code in (302, 307) and r.headers["location"] == "/admin"
    page = c.get("/admin")
    assert page.status_code == 200 and "phone-ctl 计费管理台" in page.text
    assert "btok" not in page.text and 'id="tokenInput"' in page.text
    for marker in ("cardsBody", "ordersBody", "ledgerBody", "webhookBody", "generateCards", "orderAction"):
        assert marker in page.text
    _js_check(page.text)
    h = {"X-Billing-Admin-Token": "btok"}
    # plans
    plans = c.get("/plans").json()["plans"]
    assert any(p["id"] == "pro" for p in plans)
    # cards generate/list
    g = c.post("/cards/generate", headers=h, json={"plan_id": "pro", "count": 2, "batch": "ui-b"})
    assert g.status_code == 200 and len(g.json()["codes"]) == 2
    cards = c.get("/cards", headers=h).json()["cards"]
    assert len(cards) == 2 and cards[0]["tail"] and cards[0]["redeemed"] is False
    assert c.get("/cards", headers=h, params={"redeemed": "false"}).json()["cards"]
    # orders create/pay/refund/ledger
    o = c.post("/orders", headers=h, json={"tenant_id": t["id"], "plan_id": "pro", "note": "ui"}).json()["order"]
    oid = o["order_id"]
    assert c.get("/orders", headers=h).json()["orders"][0]["order_id"] == oid
    paid = c.post(f"/orders/{oid}/pay", headers=h, json={})
    assert paid.status_code == 200 and paid.json()["ok"] is True
    led = c.get("/ledger", headers=h).json()["ledger"]
    assert any(x["tenant_id"] == t["id"] and x["kind"] == "order_paid" for x in led)
    ref = c.post(f"/orders/{oid}/refund", headers=h, json={"reason": "ui refund"})
    assert ref.status_code == 200 and ref.json()["ok"] is True
    assert c.get("/webhook/events", headers=h).status_code == 200
    # 无 token 管理接口 401
    assert c.get("/cards").status_code == 401


def test_audit_admin_page_and_contract(tmp_path: Path):
    app = create_audit_app(admin_token="atok", db_path=str(tmp_path / "audit.db"))
    c = TestClient(app)
    r = c.get("/", follow_redirects=False)
    assert r.status_code in (302, 307) and r.headers["location"] == "/admin"
    page = c.get("/admin")
    assert page.status_code == 200 and "phone-ctl 审计日志" in page.text
    assert "atok" not in page.text and 'id="tokenInput"' in page.text
    for marker in ("eventsBody", "fService", "queryBtn", "offset", "total"):
        assert marker in page.text
    _js_check(page.text)
    h = {"X-Audit-Admin-Token": "atok"}
    assert c.post("/events", headers=h, json={"service": "cloud", "actor_type": "admin", "actor_id": "x",
                                              "action": "http.post", "target_type": "path", "target_id": "/tenants",
                                              "result": "200"}).status_code == 200
    ev = c.get("/events", headers=h, params={"service": "cloud", "limit": 10}).json()
    assert ev["total"] == 1 and ev["events"][0]["action"] == "http.post"
    assert c.get("/events").status_code == 401
