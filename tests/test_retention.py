from __future__ import annotations

import json
import os
import time

from phonectl.retention import prune_runs


def _mk(path, days_old):
    path.mkdir(parents=True, exist_ok=True)
    (path / "run.json").write_text("{}")
    ts = time.time() - days_old * 86400
    os.utime(path, (ts, ts))
    return path


def test_prune_dry_run_then_real(tmp_path):
    old = _mk(tmp_path / "old-run", 40)
    _mk(tmp_path / "new-run", 1)
    removed = prune_runs(tmp_path, 30, dry_run=True)
    assert [r["run_id"] for r in removed] == ["old-run"]
    assert old.exists() and not (tmp_path / "prune-manifest.jsonl").exists()

    removed = prune_runs(tmp_path, 30)
    assert [r["run_id"] for r in removed] == ["old-run"]
    assert not old.exists() and (tmp_path / "new-run").exists()
    lines = (tmp_path / "prune-manifest.jsonl").read_text().strip().splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["run_id"] == "old-run"


def test_prune_disabled_or_missing(tmp_path):
    assert prune_runs(tmp_path / "nope", 30) == []
    _mk(tmp_path / "old", 90)
    assert prune_runs(tmp_path, 0) == []


def test_prune_ignores_plain_files(tmp_path):
    (tmp_path / "token").write_text("x")
    assert prune_runs(tmp_path, 1) == []
