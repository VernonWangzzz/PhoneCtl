"""tests/test_services_pg.py — 各微服务 create_app 在 PHONECTL_DB_BACKEND=postgres 下的 health 与基本读写。"""
from __future__ import annotations

import os
from pathlib import Path

from fastapi.testclient import TestClient

from services.audit.app import create_app as audit_app
from services.billing.app import create_app as billing_app
from services.cloud.app import create_app as cloud_app
from services.market.app import create_app as market_app
from tests.pg_util import isolated_schema


def test_services_health_sqlite(tmp_path: Path):
    c = TestClient(cloud_app(admin_token="a", db_path=str(tmp_path / "t.db")))
    assert c.get("/health").json()["db_backend"] == "sqlite"
    m = TestClient(market_app(admin_token="a", db_path=str(tmp_path / "m.db")))
    assert m.get("/health").json()["db_backend"] == "sqlite"
    a = TestClient(audit_app(admin_token="a", db_path=str(tmp_path / "a.db")))
    assert a.get("/health").json()["db_backend"] == "sqlite"
    b = TestClient(billing_app(admin_token="a", billing_db=str(tmp_path / "b.db")))
    assert b.get("/health").json()["db_backend"] == "sqlite"


def test_services_postgres_backend_via_env(postgres_dsn: str, tmp_path: Path, monkeypatch):
    apps = []
    try:
        with isolated_schema(postgres_dsn) as (_schema, scoped):
            monkeypatch.setenv("PHONECTL_DB_BACKEND", "postgres")
            monkeypatch.setenv("PHONECTL_POSTGRES_DSN", scoped)
            ca = cloud_app(admin_token="adm", db_path=str(tmp_path / "ignored.db")); apps.append(ca)
            c = TestClient(ca)
            assert c.get("/health").json()["db_backend"] == "postgres"
            r = c.post("/tenants", headers={"X-Cloud-Admin-Token": "adm"}, json={"name": "PG租户"})
            assert r.status_code in (200, 201), r.text
            assert c.get("/tenants", headers={"X-Cloud-Admin-Token": "adm"}).status_code == 200
            ma = market_app(admin_token="adm", db_path=str(tmp_path / "ignored2.db")); apps.append(ma)
            m = TestClient(ma)
            assert m.get("/health").json()["db_backend"] == "postgres"
            aa = audit_app(admin_token="adm", db_path=str(tmp_path / "ignored3.db")); apps.append(aa)
            a = TestClient(aa)
            assert a.get("/health").json()["db_backend"] == "postgres"
            r2 = a.post("/events", headers={"X-Audit-Admin-Token": "adm"},
                        json={"service": "t", "actor_type": "master", "actor_id": "m",
                              "action": "act", "target_type": "x", "target_id": "1", "detail": {"a": 1}})
            assert r2.status_code == 200, r2.text
            ba = billing_app(admin_token="adm", billing_db=str(tmp_path / "ignored4.db")); apps.append(ba)
            b = TestClient(ba)
            assert b.get("/health").json()["db_backend"] == "postgres"
            for app in apps:
                st = getattr(app.state, "store", None)
                if st is not None and hasattr(st, "close"):
                    st.close()
            apps = []
    finally:
        for app in apps:
            st = getattr(app.state, "store", None)
            if st is not None and hasattr(st, "close"):
                st.close()
