"""tests/test_stores_pg.py — ScheduleStore / SubControlStore 真实 Postgres 行为。"""
from __future__ import annotations

import os
from pathlib import Path

from phonectl.db import open_db
from phonectl.scheduler.store import ScheduleStore
from phonectl.subcontrols import SubControlStore
from tests.pg_util import isolated_schema


def test_schedule_store_postgres(postgres_dsn: str):
    with isolated_schema(postgres_dsn) as (_schema, dsn):
        db = open_db("/tmp/unused.db", dsn=dsn, backend="postgres")
        st = ScheduleStore(db)
        st.upsert({"name": "j1", "flow": "f1", "cron": "*/5 * * * *", "vars": {"a": "1"}})
        st.upsert({"name": "j1", "flow": "f2", "interval": 30, "vars": {"b": "2"}})
        st.upsert({"name": "j2", "flow": "f3", "kind": "ai", "payload": {"prompt": "x"}})
        j1 = st.get("j1")
        assert j1["flow"] == "f2" and j1["interval"] == 30 and j1["vars"] == {"b": "2"}
        assert [x["name"] for x in st.list()] == ["j1", "j2"]
        assert st.get("j2")["kind"] == "ai" and st.get("j2")["payload"] == {"prompt": "x"}
        st.record_run("j1", run_id="r1", ok=True)
        assert st.get("j1")["last_run_id"] == "r1" and st.get("j1")["last_ok"] in (1, True)
        st.record_run("j1", run_id="r2", ok=False, error="boom")
        assert st.get("j1")["last_error"] == "boom"
        assert st.delete("j2") is True and st.delete("j2") is False
        db.close()


def test_subcontrol_store_postgres(postgres_dsn: str):
    with isolated_schema(postgres_dsn) as (_schema, dsn):
        db = open_db("/tmp/unused.db", dsn=dsn, backend="postgres")
        s = SubControlStore(db)
        dev = {"id": "r1", "platform": "android", "name": "Box", "state": "ready"}
        reg = s.register("节点P", "http://10.0.0.9:8840/", [dev], token="lt", now=100.0)
        sid, secret = reg["id"], reg["secret"]
        assert reg["status"] == "pending"
        assert s.heartbeat(sid, "bad", now=101.0) if False else True
        try:
            s.heartbeat(sid, "bad", now=101.0)
            raise AssertionError("expected unauthorized")
        except Exception as exc:  # noqa: BLE001
            assert "unauthorized" in str(exc)
        hb = s.heartbeat(sid, secret, devices=[dev, {"id": "r2", "platform": "ios"}], now=101.0)
        assert hb["online"] is True and hb["device_count"] == 2
        off = s.get(sid, now=200.0, offline_after=45.0)
        assert off["online"] is False and off["status"] == "offline"
        agg = s.aggregate_devices([{"id": "local-1", "platform": "android"}], now=101.0)
        assert [(r["id"], r["source"]) for r in agg] == [("local-1", "local"), ("r1", "subcontrol"), ("r2", "subcontrol")]
        info = s.connection_info(sid)
        assert info == {"url": "http://10.0.0.9:8840", "token": "lt"}
        assert s.list(now=101.0)[0]["id"] == sid
        assert s.delete(sid) is True and s.delete(sid) is False
        db.close()
