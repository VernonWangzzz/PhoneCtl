"""tests/test_stores2_pg.py — Market / License / Script store 真实 Postgres 行为。"""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from phonectl.db import open_db
from services.licensing.script_store import ScriptStore
from services.licensing.store import LicenseStore
from services.market.store import MarketError, MarketStore
from tests.pg_util import isolated_schema

SCRIPT = "console.log('v1');\n"


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def test_market_store_postgres(postgres_dsn: str):
    with isolated_schema(postgres_dsn) as (_schema, dsn):
        db = open_db("/tmp/u.db", dsn=dsn, backend="postgres")
        st = MarketStore(db)
        item = st.create_listing("蓝牙助手", SCRIPT, description="搜索蓝牙", version="1.0.0",
                                 filename="bt.js", author="t", price_cents=0)
        lid = item["id"]
        assert item["status"] == "pending" and len(item["versions"]) == 1
        try:
            st.download(lid)
            raise AssertionError("expected not_approved")
        except MarketError as e:
            assert e.code == "not_approved"
        v2 = st.add_version(lid, SCRIPT + "//v2", "1.1.0", changelog="fix")
        assert v2["version"] == "1.1.0" and len(v2["versions"]) == 2
        try:
            st.add_version(lid, SCRIPT, "1.1.0")
            raise AssertionError("expected duplicate")
        except MarketError as e:
            assert e.code == "duplicate_version"
        appr = st.review(lid, "approve", reviewer="r")
        assert appr["status"] == "approved"
        g1 = st.download(lid, actor="u1")
        g2 = st.download(lid, actor="u2")
        assert g1["content"] == v2["content"] and g2["downloads"] == 2
        # canary 列迁移/灰度回滚
        can = st.set_canary(lid, SCRIPT + "//canary", "1.2.0", changelog="c")
        assert can["canary_status"] == "pending"
        st.review_canary(lid, "approve", reviewer="r")
        st.set_canary_percent(lid, 50)
        assert st.list_listings(status="approved")["total"] == 1
        assert st.stats()["downloads"] == 2
        assert st.delete_listing(lid) is True and st.delete_listing(lid) is False
        db.close()


def test_license_and_script_store_postgres(postgres_dsn: str):
    with isolated_schema(postgres_dsn) as (_schema, dsn):
        db = open_db("/tmp/u.db", dsn=dsn, backend="postgres")
        lic = LicenseStore(db)
        now = datetime(2026, 12, 23, 12, 0, 0, tzinfo=timezone.utc)
        payload = {"jti": "j1", "device_code": "dev1", "plan": "pro", "features": ["ocr"],
                   "max_concurrency": 1, "max_devices": 1,
                   "issued_at": _iso(now), "expires_at": _iso(now + timedelta(days=30))}
        rec = lic.record_license(payload, now=now.timestamp())
        assert rec["jti"] == "j1" and rec["status"] == "active" and rec["features"] == ["ocr"]
        a1 = lic.activate(jti="j1", device_code="dev1", fingerprint="fp1", max_devices=1,
                          max_concurrency=1, lease_ttl=120, now=1000.0)
        assert a1["ok"] is True
        a2 = lic.activate(jti="j1", device_code="dev2", fingerprint="fp2", max_devices=1,
                          max_concurrency=1, lease_ttl=120, now=1000.0)
        assert a2["ok"] is False and a2["code"] == "device_limit_reached"
        hb = lic.heartbeat(jti="j1", device_code="dev1", fingerprint="fp1", max_concurrency=1,
                           lease_ttl=120, now=1010.0)
        assert hb["ok"] is True
        rv = lic.revoke_license("j1", reason="fraud", now=now.timestamp())
        assert rv["ok"] is True and rv["changed"] is True and lic.is_revoked("j1") is True
        assert len(lic.license_events("j1")) >= 2
        assert lic.list_licenses(status="revoked")["licenses"][0]["jti"] == "j1"

        sc = ScriptStore(db)
        out = sc.create_key("script-A", plan="pro", days=5, max_devices=2, now=now)
        key, kid = out["key"], out["key_id"]
        v = sc.verify(script_id="script-A", license_key=key, fingerprint="fpX", nonce="n1",
                      ttl_s=300, now=now.timestamp())
        assert v["ok"] is True
        # 同 nonce 重放被拒（窗口内）
        v2 = sc.verify(script_id="script-A", license_key=key, fingerprint="fpX", nonce="n1",
                       ttl_s=300, now=now.timestamp() + 1)
        assert v2["ok"] is False and v2["code"] == "nonce_replayed"
        hb2 = sc.heartbeat(session_token=v["session_token"], ttl_s=300, now=now.timestamp() + 2)
        assert hb2["ok"] is True
        sc.add_blacklist("fpX", reason="bad")
        assert sc.is_blacklisted("fpX") is True
        # 吊销后校验被拒
        rk = sc.revoke_key(kid, reason="fraud", now=now.timestamp())
        assert rk.get("ok") is True
        v3 = sc.verify(script_id="script-A", license_key=key, fingerprint="fpX2", nonce="n3",
                       ttl_s=300, now=now.timestamp() + 3)
        assert v3["ok"] is False and v3["code"] == "key_revoked"
        db.close()
