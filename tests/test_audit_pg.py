"""tests/test_audit_pg.py — AuditStore 双后端（SQLite 回归 + 真实 Postgres 行为/并发）。"""
from __future__ import annotations

import threading
from pathlib import Path

from phonectl.db import open_db
from services.audit.store import AuditStore
from tests.pg_util import isolated_schema


def _exercise(store: AuditStore) -> None:
    r1 = store.record(service="control", actor_type="master", actor_id="m", action="http.post",
                      target_type="path", target_id="/x", result="200", detail={"a": 1}, ts=100.0)
    r2 = store.record(service="cloud", actor_type="tenant", actor_id="t1", action="http.put",
                      target_type="path", target_id="/y", result="403", ts=200.0)
    assert r1["id"] != r2["id"] and r1["detail"] == {"a": 1} and r2["detail"] == {}
    assert r1["ts"] == 100.0 and r1["service"] == "control"
    assert store.count() == 2 and store.count(service="cloud") == 1
    assert [r["id"] for r in store.query(service="control")] == [r1["id"]]
    assert store.query(since=150.0)[0]["id"] == r2["id"]
    # 归档：按 ts 选 + 按 id 删（分块 >500 的 IN 占位符也覆盖）
    sel = store.select_for_archive(150.0)
    assert [r["id"] for r in sel] == [r1["id"]]
    assert store.delete_ids([]) == 0
    assert store.delete_ids([r1["id"]]) == 1 and store.count() == 1
    # 告警冷却 upsert
    assert store.get_alert_state("rule1") is None
    store.set_alert_state("rule1", 10.0)
    store.set_alert_state("rule1", 20.0)
    assert store.get_alert_state("rule1") == 20.0


def test_audit_store_sqlite(tmp_path: Path):
    st = AuditStore(tmp_path / "audit.db")
    _exercise(st)
    # 并发写 20 条 id 唯一
    ids: list[int] = []
    lock = threading.Lock()

    def worker(i: int) -> None:
        r = st.record(service="control", actor_type="master", actor_id="m", action="tick", detail={"i": i})
        with lock:
            ids.append(r["id"])

    ts = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(ids) == 20 and len(set(ids)) == 20
    st.close()


def test_audit_store_postgres(postgres_dsn: str):
    with isolated_schema(postgres_dsn) as (_schema, dsn):
        db = open_db("/tmp/unused.db", dsn=dsn, backend="postgres")
        st = AuditStore(db)
        _exercise(st)
        # 并发写：多线程各自 psycopg 连接（identity 生成唯一 id）
        ids: list[int] = []
        errs: list[Exception] = []
        lock = threading.Lock()

        def worker(i: int) -> None:
            try:
                r = st.record(service="control", actor_type="master", actor_id="m", action="tick",
                              detail={"i": i})
                with lock:
                    ids.append(r["id"])
            except Exception as exc:  # noqa: BLE001
                with lock:
                    errs.append(exc)

        ts = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        assert not errs, errs
        assert len(ids) == 20 and len(set(ids)) == 20
        assert st.count() == 21  # _exercise 删除 r1 后剩 r2=1 + 20 并发
        db.close()
