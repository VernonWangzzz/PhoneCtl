"""tests/test_bench_control.py — 控制面微基准工具（指标/JSON/退出码/CLI）。"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("bench_control", ROOT / "tools" / "bench-control.py")
assert _spec and _spec.loader
bench = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bench)


def test_bench_run_report_shape_and_metrics(tmp_path: Path):
    rep = bench.run_bench(devices=2, iterations=3, out_dir=str(tmp_path))
    assert rep["ok"] is True and rep["kind"] == "control-microbench"
    assert rep["devices"] == 2 and rep["iterations"] == 3
    for key in ("observe_ms", "screenshot_ms", "tap_ms", "flow_run_ms", "group_action_ms"):
        s = rep["latency_ms"][key]
        assert s["count"] == 3 and s["p50"] <= s["p95"] <= s["max"] and s["mean"] >= 0
    saved = json.loads(Path(rep["report_path"]).read_text(encoding="utf-8"))
    assert saved["latency_ms"]["tap_ms"]["count"] == 3
    assert (tmp_path / "bench-control.json").is_file()


def test_bench_stats_and_cli(tmp_path: Path, capsys, monkeypatch):
    # _stats 空/边界
    z = bench._stats([])
    assert z == {"count": 0, "mean": 0.0, "p50": 0.0, "p95": 0.0, "max": 0.0}
    s = bench._stats([1.0, 2.0, 3.0, 4.0])
    assert s["max"] == 4.0 and s["p50"] in (2.0, 3.0)
    import sys as _sys

    old = _sys.argv
    try:
        _sys.argv = ["bench-control.py", "--devices", "1", "--iterations", "1", "--out", str(tmp_path / "o"),
                     "--json"]
        rc = bench.main()
    finally:
        _sys.argv = old
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and out["devices"] == 1 and out["latency_ms"]["flow_run_ms"]["count"] == 1
