from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from services.licensing.app import create_app
from services.licensing.license import decode_license, generate_keypair, issue_license, verify_license
from services.licensing.store import LicenseStore


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _payload(now: datetime, *, jti: str = "j1", days: int = 30, device_code: str = "DEV-1",
             plan: str = "pro", features: list[str] | None = None, md: int = 2, mc: int = 1) -> dict:
    return {
        "jti": jti, "device_code": device_code, "plan": plan, "features": features or [],
        "max_devices": md, "max_concurrency": mc,
        "issued_at": _iso(now), "expires_at": _iso(now + timedelta(days=days)),
    }


def test_store_registry_list_status_and_renew(tmp_path: Path):
    st = LicenseStore(tmp_path / "lic.db")
    now = datetime(2026, 12, 23, 10, 0, 0, tzinfo=timezone.utc)
    st.record_license(_payload(now, jti="j-active", days=30), now=now.timestamp())
    st.record_license(_payload(now, jti="j-expiring", days=3), now=now.timestamp())
    st.record_license(_payload(now, jti="j-expired", days=-1), now=now.timestamp())

    all_ = st.list_licenses(now=now)
    assert all_["total"] == 3 and {x["jti"] for x in all_["licenses"]} == {"j-active", "j-expiring", "j-expired"}
    by_status = {x["jti"]: x["status"] for x in all_["licenses"]}
    assert by_status == {"j-active": "active", "j-expiring": "expiring", "j-expired": "expired"}
    assert st.list_licenses(status="expiring", now=now)["total"] == 1
    assert st.list_licenses(q="j-act", now=now)["licenses"][0]["jti"] == "j-active"
    assert st.list_licenses(limit=1, offset=0, now=now)["total"] == 3
    assert len(st.list_licenses(limit=1, offset=0, now=now)["licenses"]) == 1

    # 续期：从 max(当前到期, now) 起延长
    r = st.renew_license("j-active", days=10, now=now + timedelta(days=1))
    assert r["ok"] is True
    lic = r["license"]
    assert lic["renewed_count"] == 1
    assert lic["expires_at"] == _iso(now + timedelta(days=40))
    assert r["token_payload"]["jti"] == "j-active" and r["token_payload"]["expires_at"] == lic["expires_at"]
    # 已过期许可证从 now 起续
    r2 = st.renew_license("j-expired", days=5, now=now)
    assert r2["ok"] is True and r2["license"]["expires_at"] == _iso(now + timedelta(days=5))
    # 顺带改套餐/配额
    r3 = st.renew_license("j-active", days=1, plan="team", features=["android", "scripts"],
                          max_devices=5, max_concurrency=3, now=now)
    assert r3["ok"] is True and r3["license"]["plan"] == "team"
    assert r3["license"]["features"] == ["android", "scripts"]
    assert r3["license"]["max_devices"] == 5 and r3["license"]["max_concurrency"] == 3
    # 参数错误
    assert st.renew_license("j-active", days=0, now=now)["code"] == "bad_request"
    assert st.renew_license("j-active", days=1, expires_at=_iso(now + timedelta(days=5)), now=now)["code"] == "bad_request"
    assert st.renew_license("j-active", expires_at="not-a-date", now=now)["code"] == "bad_request"
    assert st.renew_license("j-active", expires_at=_iso(now - timedelta(days=1)), now=now)["code"] == "bad_request"
    assert st.renew_license("nope", days=1, now=now)["code"] == "not_found"

    # 吊销：停用激活 + 禁止续期 + 事件
    st.activate(jti="j-active", device_code="DEV-1", fingerprint="fp1", max_devices=5, max_concurrency=3, now=now.timestamp())
    assert len(st.list_active("j-active")) == 1
    rv = st.revoke_license("j-active", reason="chargeback", now=now)
    assert rv == {"ok": True, "changed": True, "jti": "j-active", "deactivated": 1}
    assert st.is_revoked("j-active") is True and st.list_active("j-active") == []
    assert st.get_license("j-active")["status"] == "revoked"
    assert st.get_license("j-active")["revoke_reason"] == "chargeback"
    assert st.list_licenses(status="revoked")["total"] == 1
    assert st.renew_license("j-active", days=1, now=now)["code"] == "revoked"
    assert st.revoke_license("j-active")["changed"] is False  # 幂等
    assert st.revoke_license("missing")["code"] == "not_found"
    actions = [e["action"] for e in st.license_events("j-active")]
    assert actions[0] == "revoke" and "renew" in actions and "issue" in actions
    st.close()


def test_http_issue_list_renew_revoke_and_verify_rejects_revoked(tmp_path: Path):
    priv, pub = generate_keypair()
    app = create_app(public_key=pub, private_key=priv, db_path=str(tmp_path / "lic.db"), lease_ttl=60)
    c = TestClient(app)
    assert c.get("/health").json()["store_ready"] is True
    assert c.get("/licenses").json()["total"] == 0

    issued = c.post("/issue", json={"device_code": "DEV-A", "plan": "pro", "days": 30,
                                    "features": ["android"], "max_devices": 2, "max_concurrency": 1}).json()
    tok = issued["token"]
    jti = issued["jti"]
    assert jti and issued["expires_at"]
    tok2 = c.post("/issue", json={"device_code": "DEV-B", "plan": "team", "days": 3,
                                  "jti": "fixed-jti"}).json()["token"]
    assert decode_license(tok2)["jti"] == "fixed-jti"

    lst = c.get("/licenses").json()
    assert lst["ok"] and lst["total"] == 2
    assert c.get("/licenses?device_code=DEV-A").json()["total"] == 1
    assert c.get("/licenses?status=expiring").json()["licenses"][0]["jti"] == "fixed-jti"
    assert c.get("/licenses?q=team").json()["licenses"][0]["device_code"] == "DEV-B"
    one = c.get(f"/licenses/{jti}").json()
    assert one["ok"] and one["license"]["plan"] == "pro" and one["license"]["features"] == ["android"]
    assert one["events"][0]["action"] == "issue"
    assert c.get("/licenses/missing").json()["code"] == "not_found"

    # 续期 → 新 token 同 jti、到期更晚、validate 通过；旧 token 仍可验
    rn = c.post(f"/licenses/{jti}/renew", json={"days": 15}).json()
    assert rn["ok"] is True and rn["jti"] == jti and rn["token"] != tok
    new_payload = decode_license(rn["token"])
    assert new_payload["jti"] == jti and new_payload["expires_at"] > issued["expires_at"]
    assert rn["license"]["renewed_count"] == 1
    assert verify_license(rn["token"], pub, device_code="DEV-A")["jti"] == jti
    assert c.post("/verify", json={"token": rn["token"], "device_code": "DEV-A"}).json()["valid"] is True
    assert c.post("/verify", json={"token": tok, "device_code": "DEV-A"}).json()["valid"] is True
    # 续期参数校验
    assert c.post(f"/licenses/{jti}/renew", json={"days": 1, "expires_at": "2030-01-01T00:00:00Z"}).json()["code"] == "bad_request"
    assert c.post("/licenses/nope/renew", json={"days": 1}).json()["code"] == "not_found"

    # 吊销 → verify/activate/heartbeat 全部 rejected revoked；激活被停用；不能续期
    act = c.post("/activate", json={"token": rn["token"], "device_code": "DEV-A", "fingerprint": "fp1"}).json()
    assert act["ok"] is True
    rv = c.post(f"/licenses/{jti}/revoke", json={"reason": "fraud"}).json()
    assert rv["ok"] is True and rv["changed"] is True and rv["deactivated"] == 1
    assert rv["license"]["status"] == "revoked" and rv["license"]["revoke_reason"] == "fraud"
    v = c.post("/verify", json={"token": rn["token"], "device_code": "DEV-A"}).json()
    assert v["ok"] is False and v["valid"] is False and v["code"] == "revoked"
    a2 = c.post("/activate", json={"token": rn["token"], "device_code": "DEV-A", "fingerprint": "fp2"}).json()
    assert a2["ok"] is False and a2["code"] == "revoked"
    hb = c.post("/heartbeat", json={"token": rn["token"], "device_code": "DEV-A", "fingerprint": "fp1"}).json()
    assert hb["ok"] is False and hb["code"] == "revoked"
    assert c.get(f"/activations/{jti}").json()["activations"] == []
    assert c.post(f"/licenses/{jti}/renew", json={"days": 1}).json()["code"] == "revoked"
    assert c.get("/licenses?status=revoked").json()["total"] == 1
    detail = c.get(f"/licenses/{jti}").json()
    assert detail["license"]["revoked"] is True and detail["events"][0]["action"] == "revoke"


def test_http_registry_fail_closed(tmp_path: Path):
    # 全未配置：无 store，全部 not_configured / 503
    c = TestClient(create_app(public_key="", private_key="", db_path=str(tmp_path / "u.db")))
    assert c.get("/health").json()["store_ready"] is False
    assert c.get("/licenses").json()["code"] == "not_configured"
    assert c.get("/licenses/x").json()["code"] == "not_configured"
    assert c.post("/licenses/x/renew", json={"days": 1}).json()["code"] == "not_configured"
    assert c.post("/licenses/x/revoke", json={}).json()["code"] == "not_configured"
    # 只有公钥：可查/可吊销，但续期需私钥 → 503
    priv2, pub = generate_keypair()
    c2 = TestClient(create_app(public_key=pub, private_key="", db_path=str(tmp_path / "p.db")))
    assert c2.post("/licenses/x/renew", json={"days": 1}).status_code == 503
    tok = issue_license(priv2, device_code="DEV-Z", days=5, jti="extern-jti")
    # 外部签发（未走 /issue）的 token：列表里没有、auth 仍可用（除非被登记吊销）
    assert c2.post("/verify", json={"token": tok, "device_code": "DEV-Z"}).json()["valid"] is True
    assert c2.get("/licenses").json()["total"] == 0
    assert c2.post("/licenses/extern-jti/revoke", json={"reason": "x"}).json()["code"] == "not_found"
