from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from services.licensing.app import create_app
from services.licensing.license import generate_keypair, issue_license
from services.licensing.store import LicenseStore


def test_store_device_limit_concurrency_lease_and_heartbeat(tmp_path: Path):
    st = LicenseStore(tmp_path / "lic.db")
    kw: dict = dict(jti="J1", device_code="DEV-1", max_devices=2, max_concurrency=1, lease_ttl=10)
    r1 = st.activate(fingerprint="fp1", now=100, **kw)
    assert r1["ok"] and r1["kind"] == "activated" and r1["active_devices"] == 1
    # 同指纹幂等
    r1b = st.activate(fingerprint="fp1", now=101, **kw)
    assert r1b["ok"] and r1b["kind"] == "already_active" and r1b["active_devices"] == 1
    # fp1 租约仍活跃（101-10=91 <= 100）→ 并发上限 1 拒绝 fp2
    r2 = st.activate(fingerprint="fp2", now=101, **kw)
    assert r2["ok"] is False and r2["code"] == "concurrency_limit_reached" and r2["live_others"] == 1
    # 租约过期后可激活 fp2
    r2b = st.activate(fingerprint="fp2", now=200, **kw)
    assert r2b["ok"] and r2b["active_devices"] == 2
    # 设备数上限 2
    r3 = st.activate(fingerprint="fp3", now=300, **kw)
    assert r3["ok"] is False and r3["code"] == "device_limit_reached"
    # 心跳：fp1 活跃（虽然 last_seen 100，但 active=1，且 fp2 last_seen 200 < 290 不算 live）
    hb = st.heartbeat(jti="J1", device_code="DEV-1", fingerprint="fp1", max_concurrency=1,
                      lease_ttl=10, now=300)
    assert hb["ok"] and hb["live_others"] == 0 and hb["activation"]["last_seen_at"] == 300.0
    # fp3 未激活
    hb3 = st.heartbeat(jti="J1", device_code="DEV-1", fingerprint="fp3", max_concurrency=1,
                       lease_ttl=10, now=300)
    assert hb3["ok"] is False and hb3["code"] == "not_activated"
    # 并发：fp1 刚心跳 now=300，fp2 心跳 now=305 时 fp1 为 live other → 拒绝
    hb2 = st.heartbeat(jti="J1", device_code="DEV-1", fingerprint="fp2", max_concurrency=1,
                       lease_ttl=10, now=305)
    assert hb2["ok"] is False and hb2["code"] == "concurrency_limit_reached"
    # 停用 fp1 后可激活 fp3（设备槽位释放）
    assert st.deactivate(jti="J1", device_code="DEV-1", fingerprint="fp1") is True
    r3b = st.activate(fingerprint="fp3", now=400, **kw)
    assert r3b["ok"] and r3b["active_devices"] == 2
    actives = {a["fingerprint"] for a in st.list_active("J1")}
    assert actives == {"fp2", "fp3"}
    # 空指纹
    assert st.activate(fingerprint="", jti="J1", device_code="DEV-1", max_devices=2, max_concurrency=1)["code"] == "bad_request"
    assert st.deactivate(jti="J1") is True
    assert st.list_active("J1") == []
    st.close()


def test_http_activate_heartbeat_deactivate_flow(tmp_path: Path):
    priv, pub = generate_keypair()
    app = create_app(public_key=pub, private_key=priv, db_path=str(tmp_path / "lic.db"), lease_ttl=120)
    c = TestClient(app)
    r = c.post("/issue", json={"device_code": "DEV-H", "plan": "pro", "days": 30,
                               "max_devices": 2, "max_concurrency": 2})
    token = r.json()["token"]
    # 激活 3 个指纹 → 第 3 个超设备数
    a1 = c.post("/activate", json={"token": token, "fingerprint": "fp1"}).json()
    assert a1["ok"] is True and a1["kind"] == "activated" and a1["active_devices"] == 1
    a1b = c.post("/activate", json={"token": token, "fingerprint": "fp1"}).json()
    assert a1b["ok"] is True and a1b["kind"] == "already_active"
    a2 = c.post("/activate", json={"token": token, "fingerprint": "fp2"}).json()
    assert a2["ok"] is True and a2["active_devices"] == 2
    a3 = c.post("/activate", json={"token": token, "fingerprint": "fp3"}).json()
    assert a3["ok"] is False and a3["code"] == "device_limit_reached"
    # 心跳
    hb = c.post("/heartbeat", json={"token": token, "fingerprint": "fp1"}).json()
    assert hb["ok"] is True and hb["expires_soon"] is False and hb["payload"]["device_code"] == "DEV-H"
    hbx = c.post("/heartbeat", json={"token": token, "fingerprint": "nope"}).json()
    assert hbx["ok"] is False and hbx["code"] == "not_activated"
    # 设备码不匹配
    bad_dev = c.post("/activate", json={"token": token, "fingerprint": "fp1", "device_code": "OTHER"}).json()
    assert bad_dev["ok"] is False and bad_dev["code"] == "device_mismatch"
    # 坏 token
    bad_tok = c.post("/activate", json={"token": "not-a-token", "fingerprint": "fp1"}).json()
    assert bad_tok["ok"] is False and bad_tok["code"] == "bad_format"
    bad_sig = c.post("/activate", json={"token": "PCL1.bad.bad", "fingerprint": "fp1"}).json()
    assert bad_sig["ok"] is False and bad_sig["code"] == "bad_signature"
    # 停用 fp1 → fp3 可激活
    d = c.post("/deactivate", json={"token": token, "fingerprint": "fp1"}).json()
    assert d["ok"] is True and d["changed"] is True
    a3b = c.post("/activate", json={"token": token, "fingerprint": "fp3"}).json()
    assert a3b["ok"] is True and a3b["active_devices"] == 2
    # 列出激活（jti 来自 payload）
    from services.licensing.license import decode_license

    jti = decode_license(token)["jti"]
    acts = c.get(f"/activations/{jti}").json()
    assert acts["ok"] is True and {a["fingerprint"] for a in acts["activations"]} == {"fp2", "fp3"}


def test_http_activation_fail_closed_without_public_key(tmp_path: Path):
    c = TestClient(create_app(public_key="", private_key="", db_path=str(tmp_path / "x.db")))
    r = c.post("/activate", json={"token": "PCL1.a.b", "fingerprint": "fp"}).json()
    assert r["ok"] is False and r["code"] == "not_configured"
    hb = c.post("/heartbeat", json={"token": "PCL1.a.b", "fingerprint": "fp"}).json()
    assert hb["ok"] is False and hb["code"] == "not_configured"
    de = c.post("/deactivate", json={"jti": "J"}).json()
    assert de["ok"] is False and de["code"] == "not_configured"
