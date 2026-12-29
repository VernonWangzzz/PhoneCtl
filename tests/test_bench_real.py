"""tests/test_bench_real.py — 真机只读微基准工具（注入 FakeDriver 验证统计/只读/CLI）。"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

from phonectl.config import Config
from phonectl.devices.pool import DevicePool
from phonectl.perceive.chain import PerceiveChain
from phonectl.perceive.tree import TreePerceiver
from phonectl.service import AppState
from tests.conftest import FakeDriver

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("bench_real", ROOT / "tools" / "bench-real.py")
assert _spec and _spec.loader
bench = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bench)


def _state(tmp_path: Path) -> tuple[AppState, FakeDriver]:
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path)
    cfg.ensure_dirs()
    drv = FakeDriver("fake-1")
    st = AppState(cfg, pool=DevicePool([drv]), chain=PerceiveChain([TreePerceiver()]))
    st.refresh_devices()
    return st, drv


def test_real_bench_read_only_does_no_actions(tmp_path: Path):
    st, drv = _state(tmp_path)
    rep = bench.run_real_bench(st, "fake-1", iterations=3, out_dir=str(tmp_path))
    assert rep["ok"] is True and rep["allow_actions"] is False
    assert rep["latency_ms"]["observe_ms"]["count"] == 3
    assert rep["latency_ms"]["screenshot_ms"]["count"] == 3
    assert "tap_ms" not in rep["latency_ms"]
    assert drv.taps == [] and drv.pressed == []
    assert (tmp_path / "bench-real.json").is_file()


def test_real_bench_allow_actions(tmp_path: Path):
    st, drv = _state(tmp_path)
    rep = bench.run_real_bench(st, "fake-1", iterations=2, allow_actions=True, out_dir=str(tmp_path))
    assert rep["ok"] is True and rep["allow_actions"] is True
    assert rep["latency_ms"]["tap_ms"]["count"] == 2 and rep["latency_ms"]["back_ms"]["count"] == 2
    assert len(drv.taps) == 2 and drv.pressed == ["back", "back"]
    assert json.loads(Path(rep["report_path"]).read_text(encoding="utf-8"))["iterations"] == 2
