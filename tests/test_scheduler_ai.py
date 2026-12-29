from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from phonectl.ai.agent import run_agent  # noqa: F401  (导入确认无循环)
from phonectl.config import Config
from phonectl.devices.pool import DevicePool
from phonectl.perceive.chain import PerceiveChain
from phonectl.perceive.tree import TreePerceiver
from phonectl.scheduler.ai_task import fire_schedule
from phonectl.scheduler.jobs import ScheduleError, SchedulerService
from phonectl.scheduler.store import ScheduleStore
from phonectl.service import AppState
from tests.conftest import FakeDriver


class FakeLlm:
    def __init__(self):
        self.calls = 0

    def chat_completion(self, messages, tools=None, temperature=0.0):
        self.calls += 1
        if self.calls == 1:
            return {"role": "assistant", "content": "", "tool_calls": [
                {"id": "c1", "type": "function",
                 "function": {"name": "observe_many", "arguments": "{}"}}], "_usage": {"total_tokens": 30}}
        return {"role": "assistant", "content": "定时观察完成", "_usage": {"total_tokens": 20}}


def test_store_migrates_old_schema(tmp_path: Path):
    db = tmp_path / "schedules.db"
    conn = sqlite3.connect(str(db))
    conn.executescript("""
    CREATE TABLE schedules (
      name TEXT PRIMARY KEY, flow TEXT NOT NULL, flows TEXT, device_id TEXT, cron TEXT,
      interval REAL, vars TEXT NOT NULL DEFAULT '{}', enabled INTEGER NOT NULL DEFAULT 1,
      created_at TEXT NOT NULL, last_run_at TEXT, last_run_id TEXT, last_ok INTEGER, last_error TEXT
    );
    INSERT INTO schedules (name, flow, cron, created_at) VALUES ('old-flow', 'f1', '0 9 * * *', '2026-01-01T00:00:00');
    """)
    conn.commit()
    conn.close()
    store = ScheduleStore(db)
    recs = store.list()
    assert len(recs) == 1 and recs[0]["name"] == "old-flow"
    assert recs[0]["kind"] == "flow" and recs[0]["payload"] == {}
    store.upsert({"name": "new-ai", "flow": "", "kind": "ai", "interval": 60,
                  "payload": {"goal": "x"}, "created_at": "x"})
    got = store.get("new-ai")
    assert got["kind"] == "ai" and got["interval"] == 60 and got["payload"]["goal"] == "x"
    store.close()


def test_add_ai_validation_and_list(tmp_path: Path):
    svc = SchedulerService(tmp_path / "s.db", lambda rec: None)
    with pytest.raises(ScheduleError):
        svc.add_ai("a", "", interval=60)
    with pytest.raises(ScheduleError):
        svc.add_ai("a", "x", interval=60, cron="0 9 * * *")
    with pytest.raises(ScheduleError):
        svc.add_ai("a", "x")
    with pytest.raises(ScheduleError):
        svc.add_ai("a", "x", interval=0)
    with pytest.raises(ScheduleError):
        svc.add_ai("a", template="nope", interval=60)
    rec = svc.add_ai("obs", template="observe_all", devices="all", dry_run=True,
                     max_steps=5, max_tokens=500, interval=60)
    assert rec["kind"] == "ai" and rec["payload"]["template"] == "observe_all"
    assert rec["payload"]["dry_run"] is True and rec["payload"]["max_tokens"] == 500
    assert rec["payload"]["devices"] == "all"
    flow = svc.add("fjob", "my-flow", cron="0 9 * * *")
    assert flow["kind"] == "flow" and flow["flow"] == "my-flow"
    names = {r["name"]: r["kind"] for r in svc.list()}
    assert names == {"obs": "ai", "fjob": "flow"}
    svc.store.close()


def test_fire_schedule_ai_dry_run_records_run(tmp_path: Path):
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path)
    cfg.ensure_dirs()
    drv = FakeDriver("fake-1")
    state = AppState(cfg, pool=DevicePool([drv]), chain=PerceiveChain([TreePerceiver()]))
    state.refresh_devices()
    llm = FakeLlm()
    svc = SchedulerService(
        tmp_path / "schedules.db",
        lambda rec: fire_schedule(cfg, rec, ai_state=state, ai_client=llm),
    )
    svc.add_ai("obs-dry", template="observe_all", devices="all", dry_run=True, interval=3600)
    svc._fire("obs-dry")
    rec = svc.store.get("obs-dry")
    assert rec["last_ok"] == 1 and rec["last_error"] is None
    assert rec["last_run_id"] and rec["last_run_id"].startswith("ai-")
    assert llm.calls == 2 and drv.taps == []
    rep = cfg.runs_dir / rec["last_run_id"] / "report.md"
    assert rep.exists()
    text = rep.read_text()
    assert "dry-run" in text and "设备集合" in text and "定时观察完成" in text
    svc.store.close()


def test_cli_schedule_ai_add_list_remove(tmp_path: Path):
    repo = Path(__file__).resolve().parents[1]
    env = {"PHONECTL_DATA": str(tmp_path), "PHONECTL_TOKEN": "t", "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"}
    py = sys.executable
    r = subprocess.run([py, "-m", "phonectl", "schedule", "add", "ai-demo", "--interval", "3600",
                        "--template", "observe_all", "--all", "--dry-run"],
                       cwd=str(repo), capture_output=True, text=True, timeout=30,
                       env={**__import__("os").environ, **env})
    assert r.returncode == 0, r.stderr
    assert "定时 AI 任务" in r.stdout and "dry_run=True" in r.stdout
    r2 = subprocess.run([py, "-m", "phonectl", "schedule", "list"], cwd=str(repo),
                        capture_output=True, text=True, timeout=30, env={**__import__("os").environ, **env})
    assert r2.returncode == 0, r2.stderr
    assert "ai-demo" in r2.stdout and "ai:observe_all dry-run" in r2.stdout
    r3 = subprocess.run([py, "-m", "phonectl", "schedule", "remove", "ai-demo"], cwd=str(repo),
                        capture_output=True, text=True, timeout=30, env={**__import__("os").environ, **env})
    assert r3.returncode == 0 and "已删除" in r3.stdout
