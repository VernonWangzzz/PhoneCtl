from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from services.cloud.app import create_app


def make_client(tmp_path: Path):
    app = create_app(admin_token="adm-tok", db_path=str(tmp_path / "tenants.db"))
    return TestClient(app)


def test_cloud_admin_page_and_redirect(tmp_path: Path):
    c = make_client(tmp_path)
    r = c.get("/", follow_redirects=False)
    assert r.status_code in (302, 307) and r.headers["location"] == "/admin"
    page = c.get("/admin")
    assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
    html = page.text
    for marker in ("phone-ctl 云控管理台", 'id="tokenInput"', 'id="tenantsBody"', "createTenant",
                   "selectTenant", "renderKeys", "/remote-agents", "/usage"):
        assert marker in html
    assert "admin-token" not in html.lower() or "X-Cloud-Admin-Token" in html
    # 页面本身不包含真实管理 token
    assert "adm-tok" not in html


def test_cloud_admin_inline_js_syntax():
    html = (Path(__file__).resolve().parents[1] / "services" / "cloud" / "admin.html").read_text(encoding="utf-8")
    scripts = re.findall(r"<script>(.*?)</script>", html, re.S)
    assert scripts
    node = shutil.which("node")
    if not node:
        pytest.skip("node 不可用")
    for js in scripts:
        r = subprocess.run([node, "--check"], input=js, capture_output=True, text=True, timeout=20)
        assert r.returncode == 0, r.stderr


def test_cloud_admin_ui_flows_match_api_contract(tmp_path: Path):
    c = make_client(tmp_path)
    h = {"X-Cloud-Admin-Token": "adm-tok"}
    # 页面依赖的 API 契约：health/tenants/keys/devices/remote-agents/usage
    health = c.get("/health").json()
    assert health["admin_ready"] is True
    t = c.post("/tenants", headers=h, json={"name": "ui-team", "plan": "pro", "max_devices": 3,
                                             "max_concurrency": 2, "max_tasks_per_day": 100}).json()["tenant"]
    tid = t["id"]
    assert c.get("/tenants", headers=h).json()["tenants"][0]["id"] == tid
    assert c.get(f"/tenants/{tid}", headers=h).json()["tenant"]["name"] == "ui-team"
    patch = c.patch(f"/tenants/{tid}", headers=h, json={"max_devices": 4, "disabled": False,
                                                          "remote_methods": ["observe", "screenshot"]}).json()["tenant"]
    assert patch["max_devices"] == 4 and patch["remote_methods"] == ["observe", "screenshot"]
    key = c.post(f"/tenants/{tid}/keys", headers=h, json={"role": "operator", "scopes": ["flows", "devices"]}).json()["key"]
    assert key["key"].startswith("pck_")
    keys = c.get(f"/tenants/{tid}/keys", headers=h).json()["keys"]
    assert any(k["key_id"] == key["key_id"] for k in keys)
    assert c.post(f"/tenants/{tid}/devices", headers=h, json={"device_id": "dev-1"}).status_code == 200
    assert c.get(f"/tenants/{tid}/devices", headers=h).json()["devices"] == ["dev-1"]
    assert c.delete(f"/tenants/{tid}/devices/dev-1", headers=h).status_code == 200
    assert c.post(f"/tenants/{tid}/remote-agents", headers=h, json={"agent_id": "rem-1"}).status_code == 200
    assert c.get(f"/tenants/{tid}/remote-agents", headers=h).json()["remote_agents"] == ["rem-1"]
    assert c.delete(f"/tenants/{tid}/remote-agents/rem-1", headers=h).status_code == 200
    usage = c.get(f"/tenants/{tid}/usage", headers=h).json()
    assert usage["ok"] is True and "usage" in usage and usage["quota"]["max_tasks_per_day"] == 100
    assert c.delete(f"/keys/{key['key_id']}", headers=h).status_code == 200
    assert c.delete(f"/tenants/{tid}", headers=h).status_code == 200
    # 无 token 仍 401
    assert c.get("/tenants").status_code == 401
