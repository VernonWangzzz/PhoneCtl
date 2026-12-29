"""tests/test_shared_recorder.py — SharedRecorderStore/SharedRecorder（SQLite + PG，并发/隔离/持久化）。"""
from __future__ import annotations

import tempfile
import threading
from pathlib import Path

import pytest

from phonectl.db import open_db
from phonectl.flows.shared_recorder import SharedRecorderStore
from tests.pg_util import isolated_schema


def _store_sqlite(path: Path) -> SharedRecorderStore:
    return SharedRecorderStore(open_db(str(path)))


def test_shared_recorder_scope_isolation_and_persistence(tmp_path: Path):
    dbp = tmp_path / "rec.db"
    st = _store_sqlite(dbp)
    a = st.session("master")
    t1 = st.session("tenant:t1")
    a.start()
    t1.start()
    assert a.active and t1.active
    a.record("tap", label="登录")
    t1.record("observe")
    a.record("swipe", direction="left")
    assert a.steps == [{"op": "tap 登录"}, {"op": "swipe left"}]
    assert t1.steps == [{"op": "observe"}]
    a.stop()
    assert not a.active
    a.record("observe")  # stop 后不追加
    assert a.steps == [{"op": "tap 登录"}, {"op": "swipe left"}]
    # 重建 store（模拟另一副本/进程）仍能读到同一 scope
    st2 = _store_sqlite(dbp)
    a2 = st2.session("master")
    assert not a2.active and a2.steps == [{"op": "tap 登录"}, {"op": "swipe left"}]
    # 再次 start 清空步骤
    a2.start()
    assert a2.active and a2.steps == []


def test_shared_recorder_to_flow_and_invalid_kind(tmp_path: Path):
    st = _store_sqlite(tmp_path / "rec2.db")
    r = st.session("master")
    r.start()
    r.record("tap", x=1, y=2)
    flow = r.to_flow("demo")
    assert flow["name"] == "demo" and flow["description"] == "录制生成"
    assert flow["steps"] == [{"op": "tapxy 1 2"}]
    with pytest.raises(ValueError):
        r.record("badkind")


def _concurrent_append(store: SharedRecorderStore, scope: str, workers: int = 4, per: int = 25):
    r = store.session(scope)
    r.start()
    errors: list[Exception] = []

    def w(i: int) -> None:
        rr = store.session(scope)
        try:
            for j in range(per):
                assert rr.record("tap", label=f"t{i}-{j}")
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=w, args=(i,)) for i in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    steps = store.session(scope).steps
    assert len(steps) == workers * per
    assert len({s["op"] for s in steps}) == workers * per


def test_shared_recorder_concurrent_append_sqlite(tmp_path: Path):
    _concurrent_append(_store_sqlite(tmp_path / "rec3.db"), "master")


def test_shared_recorder_concurrent_append_pg(postgres_dsn: str):
    with isolated_schema(postgres_dsn) as (_schema, dsn):
        db = open_db("pg", dsn=dsn, backend="postgres")
        try:
            st = SharedRecorderStore(db)
            _concurrent_append(st, "tenant:t1")
            # 另一个 Database 实例也能读到（跨副本）
            db2 = open_db("pg2", dsn=dsn, backend="postgres")
            try:
                r2 = SharedRecorderStore(db2).session("tenant:t1")
                assert len(r2.steps) == 100
            finally:
                db2.close()
        finally:
            db.close()
