from __future__ import annotations

import json

from phonectl.config import Config
from phonectl.devices.pool import DevicePool
from phonectl.perceive.chain import PerceiveChain
from phonectl.perceive.tree import TreePerceiver
from phonectl.service import AppState
from tests.conftest import FakeDriver


def make_state(tmp_path, drivers):
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path)
    cfg.ensure_dirs()
    (tmp_path / "flows.json").write_text(json.dumps({
        "demo": {"steps": ["tap Menu", "observe"]},
    }, ensure_ascii=False))
    state = AppState(cfg, pool=DevicePool(drivers), chain=PerceiveChain([TreePerceiver()]))
    state.refresh_devices()
    return state


def test_broadcast_summary(tmp_path):
    drivers = [FakeDriver("d1"), FakeDriver("d2")]
    state = make_state(tmp_path, drivers)
    out = state.broadcast("shop-a", ["d1", "d2"], "demo",
                          flows=str(tmp_path / "flows.json"), jitter_ms=10, max_workers=2)
    assert out["group"] == "shop-a" and out["total"] == 2 and out["ok"] == 2 and out["failed"] == 0
    assert {r["device_id"] for r in out["runs"]} == {"d1", "d2"}


def test_broadcast_partial_failure_and_jitter(tmp_path):
    good = FakeDriver("d1")
    bad = FakeDriver("d2", nodes=[{"type": "Button", "label": "Other", "rect": [0, 0, 10, 10]}])
    state = make_state(tmp_path, [good, bad])
    out = state.broadcast("g", ["d1", "d2"], "demo",
                          flows=str(tmp_path / "flows.json"), jitter_ms=20)
    assert out["ok"] == 1 and out["failed"] == 1
    assert any(r["device_id"] == "d2" and not r["ok"] for r in out["runs"])


def test_broadcast_action_tap_and_isolation(tmp_path):
    good = FakeDriver("d1")
    bad = FakeDriver("d2")

    def boom(device_id, x, y, norm=True):
        raise RuntimeError("driver down")

    bad.tap = boom
    state = make_state(tmp_path, [good, bad])
    out = state.broadcast_action(["d1", "d2"], "tap", {"x": 0.5, "y": 0.25}, jitter_ms=0)
    assert out["total"] == 2 and out["ok"] == 1 and out["failed"] == 1
    by = {r["device_id"]: r for r in out["results"]}
    assert by["d1"]["ok"] and "driver down" in by["d2"]["error"]
    assert good.taps == [(0.5, 0.25, True)]


def test_broadcast_action_swipe_type_and_errors(tmp_path):
    d1 = FakeDriver("d1")
    state = make_state(tmp_path, [d1])
    state.broadcast_action(["d1"], "swipe", {"x1": 0.5, "y1": 0.7, "x2": 0.5, "y2": 0.3}, jitter_ms=0)
    assert d1.swipes and d1.swipes[0][0] == 0.5
    state.broadcast_action(["d1"], "type", {"text": "hi"}, jitter_ms=0)
    assert d1.typed == ["hi"]
    import pytest

    with pytest.raises(ValueError):
        state.broadcast_action([], "tap", {"x": 0, "y": 0})
    with pytest.raises(ValueError):
        state.broadcast_action(["d1"], "explode", {})


def test_fanout_flow_map_by_platform(tmp_path):
    import json

    ios = FakeDriver("d-ios")
    android = FakeDriver("d-android")
    android.platform = "android"
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path)
    cfg.ensure_dirs()
    flows = tmp_path / "multi.json"
    flows.write_text(json.dumps({
        "ios-flow": {"steps": ["tap Menu"]},
        "android-flow": {"steps": ["tap Add To Cart"]},
    }))
    state = AppState(cfg, pool=DevicePool([ios, android]), chain=PerceiveChain([TreePerceiver()]))
    state.refresh_devices()
    results = state.fanout("", ["d-ios", "d-android"], flows=str(flows),
                           flow_map={"ios": "ios-flow", "android": "android-flow"})
    by = {r.device_id: r for r in results}
    assert by["d-ios"].ok and by["d-android"].ok
    assert by["d-ios"].flow == "ios-flow" and by["d-android"].flow == "android-flow"
    # Menu 中心 ≈ (40/402, 810/874)；Add To Cart 中心 ≈ (200/402, 730/874)
    assert abs(ios.taps[0][0] - 40 / 402) < 0.01
    assert abs(android.taps[0][1] - 730 / 874) < 0.01


def test_fanout_flow_map_missing_flow_raises(tmp_path):
    import json

    import pytest

    from phonectl.flows.schema import FlowError

    drv = FakeDriver("d1")
    state = make_state(tmp_path, [drv])
    flows = tmp_path / "multi.json"
    flows.write_text(json.dumps({"only-ios": {"steps": ["observe"]}}))
    with pytest.raises(FlowError):
        state.fanout("", ["d1"], flows=str(flows), flow_map={"android": "nope"})
