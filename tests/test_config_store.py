"""tests/test_config_store.py — ConfigStore（SQLite 兼容 + 真实 PG 跨实例可见）。"""
from __future__ import annotations

from pathlib import Path

from phonectl.config_store import ConfigStore
from phonectl.db import open_db
from tests.pg_util import isolated_schema


def test_config_store_sqlite_basic(tmp_path: Path):
    db = open_db(str(tmp_path / "cfg.db"))
    cs = ConfigStore(db)
    assert cs.get("flows", "master") is None and cs.get_json("flows", "master", default={}) == {}
    cs.put("flows", "master", "hello")
    assert cs.get("flows", "master") == "hello"
    cs.put("flows", "master", "v2")
    assert cs.get("flows", "master") == "v2"
    cs.put_json("flows", "tenant:t1", {"demo": {"steps": ["observe"], "description": "x"}})
    assert cs.get_json("flows", "tenant:t1")["demo"]["steps"] == ["observe"]
    cs.put("profiles", "a.json", "{}")
    cs.put("profiles", "b.json", "{}")
    assert cs.list_prefix("profiles") == ["a.json", "b.json"]
    assert cs.delete("flows", "master") is True and cs.get("flows", "master") is None
    assert cs.delete("flows", "master") is False
    db.close()


def test_config_store_pg_cross_instance(postgres_dsn: str):
    with isolated_schema(postgres_dsn) as (_schema, dsn):
        db1 = open_db("c1", dsn=dsn, backend="postgres")
        db2 = open_db("c2", dsn=dsn, backend="postgres")
        try:
            c1, c2 = ConfigStore(db1), ConfigStore(db2)
            c1.put_json("flows", "master", {"demo": {"description": "d", "steps": ["log hi"]}})
            assert c2.get_json("flows", "master")["demo"]["steps"] == ["log hi"]
            c2.put("groups", "master", '{"aliases":{},"groups":{}}')
            assert c1.get("groups", "master") == '{"aliases":{},"groups":{}}'
            c1.put_json("flows", "master", {"demo": {"description": "d2", "steps": ["log v2"]}})
            assert c2.get_json("flows", "master")["demo"]["steps"] == ["log v2"]
            assert c2.list_prefix("flows") == ["master"]
        finally:
            db1.close()
            db2.close()
