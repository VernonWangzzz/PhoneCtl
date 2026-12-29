from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from services.licensing.app import create_app
from services.licensing.license import generate_keypair

ROOT = Path(__file__).resolve().parents[1]


def test_licensing_admin_page_and_flow(tmp_path: Path):
    priv, pub = generate_keypair()
    app = create_app(public_key=pub, private_key=priv, db_path=str(tmp_path / "lic.db"), lease_ttl=60)
    c = TestClient(app)
    r = c.get("/", follow_redirects=False)
    assert r.status_code in (302, 307) and r.headers["location"] == "/admin"
    page = c.get("/admin")
    assert page.status_code == 200 and "phone-ctl License 管理台" in page.text
    for marker in ("verifyToken", "issueBtn", "activateBtn", "deactivateBtn", "lookupBtn", "loadHealth",
                   "licRefreshBtn", "licList", "renewLicense", "revokeLicense", "renewedToken"):
        assert marker in page.text
    assert priv[:30] not in page.text and pub[:30] not in page.text
    scripts = re.findall(r"<script>(.*?)</script>", page.text, re.S)
    node = shutil.which("node")
    if node:
        for js in scripts:
            chk = subprocess.run([node, "--check"], input=js, capture_output=True, text=True, timeout=20)
            assert chk.returncode == 0, chk.stderr
    health = c.get("/health").json()
    assert health["verify_ready"] and health["issue_ready"] and health["activate_ready"]
    # 页面依赖的 API 契约：issue → verify → activate → heartbeat → activations → deactivate
    tok = c.post("/issue", json={"device_code": "DEV-UI", "plan": "pro", "days": 30, "features": ["android"],
                                 "max_devices": 2, "max_concurrency": 1}).json()["token"]
    assert tok.startswith("PCL1.")
    v = c.post("/verify", json={"token": tok, "device_code": "DEV-UI"}).json()
    assert v["ok"] and v["valid"] and v["payload"]["plan"] == "pro"
    bad = c.post("/verify", json={"token": tok, "device_code": "OTHER"}).json()
    assert bad["ok"] is False and bad["code"] == "device_mismatch"
    act = c.post("/activate", json={"token": tok, "device_code": "DEV-UI", "fingerprint": "fp-ui"}).json()
    assert act["ok"] is True and act["kind"] == "activated"
    jti = act["payload"]["jti"]
    hb = c.post("/heartbeat", json={"token": tok, "device_code": "DEV-UI", "fingerprint": "fp-ui"}).json()
    assert hb["ok"] is True and hb["live_others"] == 0
    acts = c.get(f"/activations/{jti}").json()
    assert acts["ok"] and len(acts["activations"]) == 1 and acts["activations"][0]["fingerprint"] == "fp-ui"
    de = c.post("/deactivate", json={"token": tok, "device_code": "DEV-UI", "fingerprint": "fp-ui"}).json()
    assert de["ok"] is True and de["changed"] is True
    assert c.get(f"/activations/{jti}").json()["activations"] == []


def test_licensing_admin_unconfigured_page_and_fail_closed(tmp_path: Path):
    app = create_app(public_key="", private_key="", db_path=str(tmp_path / "lic.db"))
    c = TestClient(app)
    page = c.get("/admin")
    assert page.status_code == 200 and "phone-ctl License 管理台" in page.text
    h = c.get("/health").json()
    assert h["verify_ready"] is False and h["issue_ready"] is False and h["activate_ready"] is False
    assert c.post("/verify", json={"token": "x"}).status_code == 503
    assert c.post("/issue", json={"device_code": "D"}).status_code == 503
    assert c.post("/activate", json={"token": "x", "fingerprint": "f"}).json()["code"] == "not_configured"
