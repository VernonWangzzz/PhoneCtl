from __future__ import annotations

import time

import pytest

from phonectl.scheduler.jobs import ScheduleError, SchedulerService


class DummyResult:
    def __init__(self, run_id="r1", ok=True, error=None):
        self.run_id = run_id
        self.ok = ok
        self.error = error


def test_add_requires_exactly_one_trigger(tmp_path):
    svc = SchedulerService(tmp_path / "s.db", lambda rec: DummyResult())
    with pytest.raises(ScheduleError):
        svc.add("x", "demo")
    with pytest.raises(ScheduleError):
        svc.add("x", "demo", cron="* * * * *", interval=5)
    with pytest.raises(ScheduleError):
        svc.add("x", "demo", cron="not a cron")
    with pytest.raises(ScheduleError):
        svc.add("x", "demo", interval=0)
    svc.shutdown()


def test_add_list_remove_persist(tmp_path):
    db = tmp_path / "s.db"
    svc = SchedulerService(db, lambda rec: DummyResult())
    rec = svc.add("nightly", "browse", device_id="fake-1", cron="0 3 * * *", variables={"q": "Latte"})
    assert rec["name"] == "nightly" and rec["cron"] == "0 3 * * *"
    svc.add("every", "demo", interval=60)
    assert [r["name"] for r in svc.list()] == ["every", "nightly"]
    svc.store.close()

    svc2 = SchedulerService(db, lambda rec: DummyResult())
    names = {r["name"]: r for r in svc2.list()}
    assert names["nightly"]["vars"] == {"q": "Latte"}
    assert svc2.remove("every") is True and svc2.remove("every") is False
    assert [r["name"] for r in svc2.list()] == ["nightly"]
    svc2.shutdown()


def test_interval_fires_and_records_run(tmp_path):
    calls = []

    def fire(rec):
        calls.append(rec["name"])
        return DummyResult(run_id=f"run-{len(calls)}")

    svc = SchedulerService(tmp_path / "s.db", fire)
    svc.add("tick", "demo", interval=0.5)
    svc.start()
    try:
        deadline = time.monotonic() + 4.0
        while len(calls) < 2 and time.monotonic() < deadline:
            time.sleep(0.1)
        assert len(calls) >= 2, f"interval job did not fire enough: {calls}"
        rec = svc.store.get("tick")
        assert rec["last_run_at"] and rec["last_ok"] == 1 and rec["last_run_id"].startswith("run-")
    finally:
        svc.shutdown()


def test_fire_error_recorded(tmp_path):
    def fire(rec):
        raise RuntimeError("boom")

    svc = SchedulerService(tmp_path / "s.db", fire)
    svc.add("bad", "demo", interval=60)
    svc._fire("bad")
    rec = svc.store.get("bad")
    assert rec["last_ok"] == 0 and "boom" in (rec["last_error"] or "")
    svc.shutdown()
