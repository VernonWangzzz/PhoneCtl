from __future__ import annotations

import hashlib
import hmac
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from services.licensing.app import create_app
from services.licensing.license import generate_keypair
from services.licensing.script_store import ScriptError, ScriptStore


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def test_script_store_verify_heartbeat_limits_and_bans(tmp_path: Path):
    st = ScriptStore(tmp_path / "script.db")
    now = datetime(2026, 12, 23, 12, 0, 0, tzinfo=timezone.utc)
    t0 = now.timestamp()

    with pytest_raises(ScriptError) as e:
        st.create_key("", days=5)
    assert e.value.code == "bad_request"

    out = st.create_key("script-A", plan="pro", days=5, max_devices=2, now=now)
    key = out["key"]
    assert key.startswith("SK-") and len(key.split("-")) == 4
    kid = out["key_id"]
    rec = out["record"]
    assert rec["script_id"] == "script-A" and rec["plan"] == "pro" and rec["max_devices"] == 2
    assert "key_hash" not in rec
    listed = st.list_keys("script-A", now=now)
    assert len(listed) == 1 and listed[0]["expired"] is False and "key" not in listed[0]

    # 错误脚本 / 错误卡密
    bad = st.verify(script_id="script-B", license_key=key, fingerprint="fp1", nonce="n0", ttl_s=30, now=t0)
    assert bad["ok"] is False and bad["code"] == "invalid_key"
    bad2 = st.verify(script_id="script-A", license_key="SK-NOPE-NOPE-NOPE", fingerprint="fp1", nonce="n0", ttl_s=30, now=t0)
    assert bad2["code"] == "invalid_key"
    # 缺少参数
    assert st.verify(script_id="script-A", license_key=key, fingerprint="", nonce="n0", now=t0)["code"] == "bad_request"

    # 正常校验 → 会话
    v = st.verify(script_id="script-A", license_key=key, fingerprint="fp1", nonce="n1", ttl_s=30, now=t0)
    assert v["ok"] is True and v["ttl_s"] == 30.0 and v["key"]["plan"] == "pro"
    tok = v["session_token"]
    assert v["expires_at"] == t0 + 30
    # nonce 重放被拒（窗口内）；窗口外可复用
    rp = st.verify(script_id="script-A", license_key=key, fingerprint="fp1", nonce="n1", ttl_s=30, now=t0 + 5)
    assert rp["ok"] is False and rp["code"] == "nonce_replayed"
    later = st.verify(script_id="script-A", license_key=key, fingerprint="fp1", nonce="n1", ttl_s=30, now=t0 + 2000)
    assert later["ok"] is True

    # 心跳续期；过期后 session_expired
    hb = st.heartbeat(session_token=tok, ttl_s=30, now=t0 + 10)
    assert hb["ok"] is True and hb["expires_at"] == t0 + 40
    assert st.heartbeat(session_token="nope", ttl_s=30, now=t0 + 10)["code"] == "session_not_found"
    exp = st.heartbeat(session_token=tok, ttl_s=30, now=t0 + 100)
    assert exp["code"] == "session_expired"
    assert st.heartbeat(session_token=tok, ttl_s=30, now=t0 + 101)["code"] == "session_inactive"

    # 设备数上限：fp1 已绑定，fp2 可绑，fp3 达到上限 2
    v2 = st.verify(script_id="script-A", license_key=key, fingerprint="fp2", nonce="n2", ttl_s=30, now=t0)
    assert v2["ok"] is True
    v3 = st.verify(script_id="script-A", license_key=key, fingerprint="fp3", nonce="n3", ttl_s=30, now=t0)
    assert v3["ok"] is False and v3["code"] == "device_limit_reached" and v3["bound_devices"] == 2
    # 老设备再次校验不占新名额（新 nonce）
    v1b = st.verify(script_id="script-A", license_key=key, fingerprint="fp1", nonce="n4", ttl_s=30, now=t0)
    assert v1b["ok"] is True

    # 登出
    lo = st.logout(session_token=v1b["session_token"])
    assert lo == {"ok": True, "changed": True}
    assert st.heartbeat(session_token=v1b["session_token"], now=t0 + 1)["code"] == "session_inactive"
    assert st.logout(session_token=v1b["session_token"])["changed"] is False

    # 黑名单：拉黑 fp1 → 心跳停用、verify 拒绝；移出后恢复
    bl = st.add_blacklist("fp1", reason="cheat", now=t0)
    assert bl["ok"] is True and bl["sessions_closed"] >= 1
    assert st.is_blacklisted("fp1") is True
    assert st.verify(script_id="script-A", license_key=key, fingerprint="fp1", nonce="n5", ttl_s=30, now=t0)["code"] == "fingerprint_blacklisted"
    assert st.heartbeat(session_token=v1b["session_token"], now=t0 + 1)["code"] == "session_inactive"
    assert len(st.list_blacklist()) == 1 and st.list_blacklist()[0]["reason"] == "cheat"
    assert st.remove_blacklist("fp1") is True and st.remove_blacklist("fp1") is False
    assert st.verify(script_id="script-A", license_key=key, fingerprint="fp1", nonce="n6", ttl_s=30, now=t0)["ok"] is True

    # 吊销卡密：会话立即停用，verify 拒绝
    rv = st.revoke_key(kid, reason="refund", now=t0)
    assert rv["ok"] is True and rv["sessions_closed"] >= 1
    assert st.verify(script_id="script-A", license_key=key, fingerprint="fp2", nonce="n7", ttl_s=30, now=t0)["code"] == "key_revoked"
    assert st.revoke_key("sk_missing")["code"] == "not_found"

    # 过期卡密
    exp_out = st.create_key("script-A", days=1, now=now)
    assert st.verify(script_id="script-A", license_key=exp_out["key"], fingerprint="fp9", nonce="n8", ttl_s=30,
                     now=t0 + 2 * 86400)["code"] == "key_expired"
    recs = {r["key_id"]: r for r in st.list_keys("script-A", now=now + timedelta(days=2))}
    assert recs[exp_out["key_id"]]["expired"] is True
    # 重复卡密
    with pytest_raises(ScriptError) as e2:
        st.create_key("script-A", key=exp_out["key"], now=now)
    assert e2.value.code == "duplicate_key"
    st.close()


class pytest_raises:
    """极简上下文管理器（避免依赖 pytest.raises 样式）。"""

    def __init__(self, exc_type):
        self.exc_type = exc_type
        self.value = None

    def __enter__(self):
        return self

    def __exit__(self, et, ev, tb):
        if et is None:
            raise AssertionError(f"did not raise {self.exc_type}")
        if issubclass(et, self.exc_type):
            self.value = ev
            return True
        return False


def _sign(secret: str, script_id: str, fp: str, nonce: str, ts: int) -> str:
    msg = f"{script_id}|{fp}|{nonce}|{ts}".encode("utf-8")
    return hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()


def test_script_http_flow_admin_token_and_hmac(tmp_path: Path):
    priv, pub = generate_keypair()
    app = create_app(public_key=pub, private_key=priv, db_path=str(tmp_path / "lic.db"),
                     admin_token="ladm", script_hmac_secret="", script_ttl=30)
    c = TestClient(app)
    h = {"X-License-Admin-Token": "ladm"}
    hh = c.get("/health").json()
    assert hh["script_ready"] is True and hh["script_admin_ready"] is True and hh["script_hmac"] is False
    assert hh["script_session_ttl_s"] == 30.0

    # 管理端 fail-closed
    assert c.post("/script/keys", json={"script_id": "s1"}).status_code == 401
    assert c.post("/script/keys", headers={"X-License-Admin-Token": "bad"}, json={"script_id": "s1"}).status_code == 401
    assert c.get("/script/keys").status_code == 401
    k = c.post("/script/keys", headers=h, json={"script_id": "s1", "plan": "pro", "days": 10, "max_devices": 1})
    assert k.status_code == 200 and k.json()["key"].startswith("SK-")
    key, kid = k.json()["key"], k.json()["key_id"]
    assert "key_hash" not in k.json()["record"]
    assert c.get("/script/keys", headers=h).json()["keys"][0]["key_tail"] == key[-4:]
    assert c.post("/script/keys", headers=h, json={"script_id": "s1", "key": key}).status_code == 409
    assert c.post("/script/keys", headers=h, json={"script_id": "", "days": 5}).status_code == 400

    # 客户端 verify → 会话；重放被拒
    v = c.post("/script/verify", json={"script_id": "s1", "license_key": key, "fingerprint": "fpA", "nonce": "nonce-1"}).json()
    assert v["ok"] is True and v["ttl_s"] == 30.0
    tok = v["session_token"]
    rp = c.post("/script/verify", json={"script_id": "s1", "license_key": key, "fingerprint": "fpA", "nonce": "nonce-1"}).json()
    assert rp["ok"] is False and rp["code"] == "nonce_replayed"
    # 设备上限 1：另一个指纹被拒
    v2 = c.post("/script/verify", json={"script_id": "s1", "license_key": key, "fingerprint": "fpB", "nonce": "nonce-2"}).json()
    assert v2["ok"] is False and v2["code"] == "device_limit_reached"
    # 心跳：成功/未知会话
    hb = c.post("/script/heartbeat", json={"session_token": tok}).json()
    assert hb["ok"] is True and hb["ttl_s"] == 30.0
    assert c.post("/script/heartbeat", json={"session_token": "nope"}).json()["code"] == "session_not_found"
    # 会话列表（管理端）
    sess = c.get("/script/sessions", headers=h).json()
    assert sess["ok"] and len(sess["sessions"]) == 1 and sess["sessions"][0]["fingerprint"] == "fpA"
    assert c.get("/script/sessions", headers=h, params={"active_only": True}).json()["sessions"][0]["active"] == 1

    # 黑名单：管理端添加 → 心跳失败 → verify 拒绝 → 移出恢复
    bl = c.post("/script/blacklist", headers=h, json={"fingerprint": "fpA", "reason": "bot"}).json()
    assert bl["ok"] is True and bl["sessions_closed"] == 1
    assert c.post("/script/heartbeat", json={"session_token": tok}).json()["code"] == "session_inactive"
    assert c.post("/script/verify", json={"script_id": "s1", "license_key": key, "fingerprint": "fpA", "nonce": "nonce-3"}).json()["code"] == "fingerprint_blacklisted"
    assert c.get("/script/blacklist", headers=h).json()["blacklist"][0]["fingerprint"] == "fpA"
    assert c.delete("/script/blacklist/fpA", headers=h).json()["removed"] is True
    assert c.delete("/script/blacklist/fpA", headers=h).json()["removed"] is False
    v3 = c.post("/script/verify", json={"script_id": "s1", "license_key": key, "fingerprint": "fpA", "nonce": "nonce-4"}).json()
    assert v3["ok"] is True
    # 吊销卡密 → 心跳失败、verify key_revoked
    rv = c.post(f"/script/keys/{kid}/revoke", headers=h, json={"reason": "refund"}).json()
    assert rv["ok"] is True and rv["sessions_closed"] == 1
    assert c.post("/script/heartbeat", json={"session_token": v3["session_token"]}).json()["code"] == "session_inactive"
    assert c.post("/script/verify", json={"script_id": "s1", "license_key": key, "fingerprint": "fpA", "nonce": "nonce-5"}).json()["code"] == "key_revoked"
    assert c.post("/script/keys/sk_missing/revoke", headers=h, json={}).status_code == 404
    # 登出
    k2 = c.post("/script/keys", headers=h, json={"script_id": "s2", "days": 5}).json()
    v4 = c.post("/script/verify", json={"script_id": "s2", "license_key": k2["key"], "fingerprint": "fpZ", "nonce": "nz"}).json()
    assert c.post("/script/logout", json={"session_token": v4["session_token"]}).json() == {"ok": True, "changed": True}
    assert c.post("/script/heartbeat", json={"session_token": v4["session_token"]}).json()["code"] == "session_inactive"

    # HMAC 签名（配置 secret 时强制）
    app2 = create_app(public_key=pub, private_key=priv, db_path=str(tmp_path / "lic2.db"),
                      admin_token="ladm", script_hmac_secret="s3cr3t", script_ttl=60)
    c2 = TestClient(app2)
    assert c2.get("/health").json()["script_hmac"] is True
    k3 = c2.post("/script/keys", headers=h, json={"script_id": "s3", "days": 5}).json()
    assert c2.post("/script/verify", json={"script_id": "s3", "license_key": k3["key"], "fingerprint": "fp", "nonce": "n"}).json()["code"] == "bad_request"
    old_ts = int(time.time()) - 1000
    assert c2.post("/script/verify", json={"script_id": "s3", "license_key": k3["key"], "fingerprint": "fp",
                                           "nonce": "n", "timestamp": old_ts,
                                           "signature": _sign("s3cr3t", "s3", "fp", "n", old_ts)}).json()["code"] == "timestamp_out_of_window"
    ts = int(time.time())
    assert c2.post("/script/verify", json={"script_id": "s3", "license_key": k3["key"], "fingerprint": "fp",
                                           "nonce": "n", "timestamp": ts, "signature": "deadbeef"}).json()["code"] == "bad_signature"
    ok = c2.post("/script/verify", json={"script_id": "s3", "license_key": k3["key"], "fingerprint": "fp",
                                         "nonce": "n", "timestamp": ts, "signature": _sign("s3cr3t", "s3", "fp", "n", ts)}).json()
    assert ok["ok"] is True and ok["session_token"]


def test_script_endpoints_fail_closed_without_store(tmp_path: Path):
    c = TestClient(create_app(public_key="", private_key="", db_path=str(tmp_path / "u.db")))
    hh = c.get("/health").json()
    assert hh["script_ready"] is False and hh["script_admin_ready"] is False
    assert c.post("/script/verify", json={"script_id": "s", "license_key": "k", "fingerprint": "f", "nonce": "n"}).json()["code"] == "not_configured"
    assert c.post("/script/heartbeat", json={"session_token": "t"}).json()["code"] == "not_configured"
    assert c.post("/script/logout", json={"session_token": "t"}).json()["code"] == "not_configured"
    assert c.post("/script/keys", headers={"X-License-Admin-Token": "x"}, json={"script_id": "s"}).status_code == 503
    # 有 key 但未配 admin token → 管理端 503
    priv, pub = generate_keypair()
    c2 = TestClient(create_app(public_key=pub, private_key=priv, db_path=str(tmp_path / "k.db"), admin_token=""))
    assert c2.post("/script/keys", headers={"X-License-Admin-Token": "x"}, json={"script_id": "s"}).status_code == 503
    assert c2.post("/script/verify", json={"script_id": "s", "license_key": "k", "fingerprint": "f", "nonce": "n"}).json()["code"] == "invalid_key"
