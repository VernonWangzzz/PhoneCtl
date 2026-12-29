from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from services.licensing.app import create_app
from services.licensing.license import (
    LicenseError,
    decode_license,
    generate_keypair,
    issue_license,
    license_expires_soon,
    verify_license,
)


def test_issue_verify_and_decode():
    priv, pub = generate_keypair()
    now = datetime(2026, 12, 22, 8, 0, tzinfo=timezone.utc)
    token = issue_license(priv, device_code="DEV-001", plan="pro", features=["android", "ios"],
                          days=30, max_concurrency=2, max_devices=3, issued_at=now, jti="fixed")
    assert token.startswith("PCL1.") and token.count(".") == 2
    p = verify_license(token, pub, device_code="DEV-001", now=now + timedelta(days=1))
    assert p["jti"] == "fixed" and p["device_code"] == "DEV-001" and p["plan"] == "pro"
    assert p["features"] == ["android", "ios"] and p["max_concurrency"] == 2 and p["max_devices"] == 3
    assert p["issued_at"] == "2026-12-22T08:00:00Z" and p["expires_at"] == "2027-01-21T08:00:00Z"
    assert decode_license(token) == p
    assert license_expires_soon(p, days=7, now=now + timedelta(days=25)) is True
    assert license_expires_soon(p, days=7, now=now + timedelta(days=1)) is False


def test_verify_rejects_tamper_wrong_key_expired_device_and_malformed():
    priv, pub = generate_keypair()
    other_priv, other_pub = generate_keypair()
    now = datetime(2026, 12, 22, 8, 0, tzinfo=timezone.utc)
    token = issue_license(priv, device_code="DEV-001", expires_at=now + timedelta(days=2), issued_at=now)
    # 篡改 payload（把 device_code 改掉而不动签名）
    parts = token.split(".")
    import base64, json
    payload = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
    payload["device_code"] = "HACKED"
    hacked = parts[0] + "." + base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=") + "." + parts[2]
    with pytest.raises(LicenseError) as e1:
        verify_license(hacked, pub, now=now)
    assert e1.value.code == "bad_signature"
    # 错误公钥
    with pytest.raises(LicenseError) as e2:
        verify_license(token, other_pub, now=now)
    assert e2.value.code == "bad_signature"
    # 过期
    with pytest.raises(LicenseError) as e3:
        verify_license(token, pub, now=now + timedelta(days=3))
    assert e3.value.code == "expired"
    # 设备码不匹配
    with pytest.raises(LicenseError) as e4:
        verify_license(token, pub, device_code="DEV-002", now=now)
    assert e4.value.code == "device_mismatch"
    # 格式非法
    for bad in ("", "abc", "PCL2.a.b", "PCL1.!!!.!!!"):
        with pytest.raises(LicenseError):
            verify_license(bad, pub, now=now)
    # 签发参数校验
    with pytest.raises(LicenseError):
        issue_license(priv, device_code="", days=1)
    with pytest.raises(LicenseError):
        issue_license(priv, device_code="X", days=0)
    with pytest.raises(LicenseError):
        issue_license(priv, device_code="X", days=1, expires_at=now + timedelta(days=3))
    with pytest.raises(LicenseError):
        issue_license(priv, device_code="X", expires_at=now - timedelta(days=1), issued_at=now)
    with pytest.raises(LicenseError):
        issue_license("not-a-key", device_code="X", days=1)


def test_license_http_service(tmp_path: Path):
    priv, pub = generate_keypair()
    app = create_app(public_key=pub, private_key=priv, db_path=str(tmp_path / "lic.db"))
    c = TestClient(app)
    h = c.get("/health").json()
    assert h["ok"] is True and h["verify_ready"] is True and h["issue_ready"] is True
    assert h["activate_ready"] is True and h["alg"] == "Ed25519" and h["lease_ttl_s"] == 120.0
    r = c.post("/issue", json={"device_code": "DEV-HTTP", "plan": "team", "features": ["scripts"],
                               "days": 10, "max_devices": 5})
    assert r.status_code == 200
    token = r.json()["token"]
    v = c.post("/verify", json={"token": token, "device_code": "DEV-HTTP"})
    assert v.status_code == 200 and v.json()["valid"] is True
    assert v.json()["payload"]["plan"] == "team" and v.json()["payload"]["max_devices"] == 5
    bad = c.post("/verify", json={"token": token, "device_code": "OTHER"}).json()
    assert bad["valid"] is False and bad["code"] == "device_mismatch"
    # 未配置密钥 → 503
    c2 = TestClient(create_app(public_key="", private_key=""))
    assert c2.get("/health").json()["verify_ready"] is False
    assert c2.post("/verify", json={"token": token}).status_code == 503
    assert c2.post("/issue", json={"device_code": "X"}).status_code == 503


def test_license_cli_keygen_issue_verify(tmp_path: Path):
    repo = Path(__file__).resolve().parents[1]
    py = sys.executable
    r1 = subprocess.run([py, "-m", "phonectl", "license", "keygen", "--out-dir", str(tmp_path)],
                        cwd=str(repo), capture_output=True, text=True, timeout=30)
    assert r1.returncode == 0, r1.stderr
    priv = tmp_path / "license-private.pem"
    pub = tmp_path / "license-public.pem"
    assert priv.is_file() and pub.is_file()
    assert (os.stat(priv).st_mode & 0o777) == 0o600
    r2 = subprocess.run([py, "-m", "phonectl", "license", "issue", "--key", str(priv),
                         "--device-code", "DEV-CLI", "--plan", "pro", "--features", "android,scripts",
                         "--days", "7", "--max-devices", "2"],
                        cwd=str(repo), capture_output=True, text=True, timeout=30)
    assert r2.returncode == 0, r2.stderr
    token = r2.stdout.strip()
    assert token.startswith("PCL1.")
    r3 = subprocess.run([py, "-m", "phonectl", "license", "verify", "--token", token,
                         "--pub", str(pub), "--device-code", "DEV-CLI"],
                        cwd=str(repo), capture_output=True, text=True, timeout=30)
    assert r3.returncode == 0, r3.stderr
    assert "✔ 有效" in r3.stdout and "DEV-CLI" in r3.stdout and '"max_devices": 2' in r3.stdout
    r4 = subprocess.run([py, "-m", "phonectl", "license", "verify", "--token", token + "x",
                         "--pub", str(pub)], cwd=str(repo), capture_output=True, text=True, timeout=30)
    assert r4.returncode == 1 and "✘" in r4.stderr
    r5 = subprocess.run([py, "-m", "phonectl", "license", "inspect", "--token", token],
                        cwd=str(repo), capture_output=True, text=True, timeout=30)
    assert r5.returncode == 0 and "DEV-CLI" in r5.stdout
