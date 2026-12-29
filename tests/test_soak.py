from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from tools.soak import DEFAULT_FLOW, run_soak

ROOT = Path(__file__).resolve().parents[1]


def test_soak_happy_iterations(tmp_path: Path):
    rep = run_soak(devices=2, workers=2, iterations=2, out=tmp_path / "soak")
    assert rep["ok"] is True and rep["total"] == 2 and rep["failed"] == 0 and rep["fail_rate"] == 0.0
    assert rep["ok_count"] == 2 and rep["p95_ms"] >= 0 and rep["max_ms"] >= 0
    assert rep["threads_growth"] <= rep["criteria"]["max_threads_extra"]
    assert rep["rss_growth_mb"] <= rep["criteria"]["max_rss_growth_mb"]
    j = json.loads((tmp_path / "soak" / "report.json").read_text(encoding="utf-8"))
    assert j["total"] == 2 and j["config"]["devices"] == 2
    md = (tmp_path / "soak" / "report.md").read_text(encoding="utf-8")
    assert "Soak 压测报告" in md and "通过" in md
    # 工作目录已清理（不留 run 堆积）
    assert not (tmp_path / "soak" / "work").exists()


def test_soak_duration_mode(tmp_path: Path):
    rep = run_soak(devices=2, workers=2, iterations=0, duration=0.8, out=tmp_path / "soak")
    assert rep["total"] >= 1 and rep["failed"] == 0 and rep["ok"] is True
    assert rep["elapsed_s"] >= 0.7


def test_soak_failure_detected_and_threshold_violation(tmp_path: Path):
    bad_flow = {"bad": {"description": "failing flow", "steps": ["tap NotExist"]}}
    rep = run_soak(devices=1, workers=1, iterations=1, flow=bad_flow,
                   out=tmp_path / "soak")
    assert rep["total"] == 1 and rep["failed"] == 1 and rep["ok"] is False
    assert rep["fail_rate"] == 1.0
    assert any("fail_rate" in v for v in rep["violations"])
    assert rep["failures"] and rep["failures"][0]["device"] == "soak-000"
    assert "NotExist" in rep["failures"][0]["error"] or "locate" in rep["failures"][0]["error"].lower()
    md = (tmp_path / "soak" / "report.md").read_text(encoding="utf-8")
    assert "未达标" in md and "fail_rate" in md


def test_soak_cli_exit_codes(tmp_path: Path):
    out = tmp_path / "cli"
    r = subprocess.run([sys.executable, str(ROOT / "tools" / "soak.py"), "--devices", "2",
                        "--workers", "2", "--iterations", "2", "--out", str(out)],
                       cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert "通过" in r.stdout
    assert (out / "report.json").exists() and (out / "report.md").exists()
    flow_file = tmp_path / "bad.json"
    flow_file.write_text(json.dumps({"bad": {"steps": ["tap NotExist"]}}), encoding="utf-8")
    r2 = subprocess.run([sys.executable, str(ROOT / "tools" / "soak.py"), "--devices", "1",
                         "--workers", "1", "--iterations", "1", "--flow-file", str(flow_file)],
                        cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert r2.returncode == 1
    assert "未达标" in r2.stdout
