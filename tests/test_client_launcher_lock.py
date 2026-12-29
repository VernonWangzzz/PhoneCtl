from __future__ import annotations

import json
import os
import time
from pathlib import Path

from phonectl import client_launcher, platforms
from phonectl.client_launcher import LaunchLock
from phonectl.config import Config


class _Proc:
    def __init__(self, rc: int | None = None, pid: int = 4242):
        self._rc = rc
        self.pid = pid

    def poll(self):
        return self._rc


def _cfg(tmp_path: Path) -> Config:
    cfg = Config(data_root=tmp_path / "data", templates_dir=tmp_path / "t", profiles_dir=tmp_path / "p")
    cfg.ensure_dirs()
    cfg.data_root.mkdir(parents=True, exist_ok=True)
    return cfg


def test_launch_creates_and_releases_lock_and_logs(tmp_path: Path, monkeypatch):
    cfg = _cfg(tmp_path)
    (cfg.data_root / "token").write_text("tok-lock-1234", encoding="utf-8")
    monkeypatch.setattr(client_launcher, "_healthy", lambda url, timeout=1.0: True)
    opened: list[str] = []
    monkeypatch.setattr(platforms, "open_url", lambda url: opened.append(url))
    res = client_launcher.launch(cfg, url="http://127.0.0.1:8840")
    assert res["ok"] is True and res["started"] is False
    assert not (cfg.data_root / ".launch.lock").exists()  # 锁已释放
    log = (cfg.data_root / "desktop-launch.log").read_text(encoding="utf-8").strip().splitlines()
    rec = json.loads(log[-1])
    assert rec["event"] == "launch" and rec["ok"] is True and rec["already_running"] is True
    assert "tok-lock-1234" not in json.dumps(rec)  # 日志里不落 token
    assert opened and "tok-lock-1234" in opened[0]


def test_launch_busy_when_lock_held(tmp_path: Path, monkeypatch):
    cfg = _cfg(tmp_path)
    lock = LaunchLock(cfg.data_root)
    assert lock.acquire(timeout=1.0) is True
    try:
        monkeypatch.setattr(client_launcher, "_healthy", lambda url, timeout=1.0: False)
        spawned: list[Path] = []
        monkeypatch.setattr(client_launcher, "spawn_serve", lambda d: spawned.append(d))
        res = client_launcher.launch(cfg, url="http://127.0.0.1:8840", wait_s=0.6, poll_s=0.05)
        assert res["ok"] is False and res.get("error") == "launch_busy"
        assert spawned == []  # 不会起第二个 serve
        assert (cfg.data_root / ".launch.lock").exists()  # 别人的锁不能被释放
    finally:
        lock.release()


def test_stale_lock_is_recovered(tmp_path: Path):
    """上次进程被 kill 留下的旧锁（> LOCK_STALE_S）应可被接管。"""
    lock_dir = tmp_path / ".launch.lock"
    lock_dir.mkdir()
    old = time.time() - (client_launcher.LOCK_STALE_S + 60)
    os.utime(lock_dir, (old, old))
    lock = LaunchLock(tmp_path)
    assert lock.acquire(timeout=0.3) is True
    lock.release()
    assert not lock_dir.exists()


def test_launch_spawn_path_logs_elapsed_and_started(tmp_path: Path, monkeypatch):
    cfg = _cfg(tmp_path)
    seq = iter([False, False, True])
    monkeypatch.setattr(client_launcher, "_healthy", lambda url, timeout=1.0: next(seq, True))
    monkeypatch.setattr(platforms, "open_url", lambda url: None)
    monkeypatch.setattr(client_launcher.subprocess, "run", lambda cmd, **kw: _Proc())
    monkeypatch.setattr(client_launcher, "spawn_serve", lambda data_dir: _Proc())
    res = client_launcher.launch(cfg, url="http://127.0.0.1:8840", wait_s=5, poll_s=0.0)
    assert res["ok"] is True and res["started"] is True
    rec = json.loads((cfg.data_root / "desktop-launch.log").read_text(encoding="utf-8").strip().splitlines()[-1])
    assert rec["started"] is True and rec["already_running"] is False
    assert isinstance(rec["elapsed_ms"], int) and rec["elapsed_ms"] >= 0


def test_launch_lock_acquire_release_semantics(tmp_path: Path):
    lock = LaunchLock(tmp_path)
    assert lock.acquire(timeout=0.3) is True
    second = LaunchLock(tmp_path)
    assert second.acquire(timeout=0.2, poll_s=0.05) is False
    lock.release()
    assert second.acquire(timeout=0.2) is True
    second.release()
