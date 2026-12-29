from __future__ import annotations

import json

import pytest

from phonectl.config import Config
from phonectl.devices.pool import DevicePool
from phonectl.evidence.session import load_run
from phonectl.perceive.chain import PerceiveChain
from phonectl.perceive.tree import TreePerceiver
from phonectl.service import AppState
from tests.conftest import FakeDriver


def make_cfg(tmp_path):
    return Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path)


def write_flows(tmp_path):
    p = tmp_path / "flows.json"
    p.write_text(json.dumps({
        "demo": {"description": "示例", "steps": ["tap Menu", "observe"]},
        "fail": {"description": "必失败", "steps": ["expect NOPE"]},
    }, ensure_ascii=False))
    return str(p)


def make_state(tmp_path, drivers=None):
    cfg = make_cfg(tmp_path)
    cfg.ensure_dirs()
    drivers = drivers or [FakeDriver()]
    state = AppState(cfg, pool=DevicePool(drivers), chain=PerceiveChain([TreePerceiver()]))
    state.refresh_devices()
    return state


def test_start_run_and_status(tmp_path):
    state = make_state(tmp_path)
    flows = write_flows(tmp_path)
    handle = state.start_run("demo", "fake-1", flows=flows)
    assert handle.done.wait(5)
    snap = state.run_status(handle.run_id)
    assert snap["state"] == "done" and snap["result"]["ok"] is True
    kinds = [e["type"] for e in snap["events"]]
    assert kinds[0] == "start" and "step" in kinds and kinds[-1] == "done"
    assert load_run(tmp_path / "runs" / handle.run_id)["meta"]["ok"] is True


def test_start_run_failure_state(tmp_path):
    state = make_state(tmp_path)
    flows = write_flows(tmp_path)
    handle = state.start_run("fail", "fake-1", flows=flows)
    assert handle.done.wait(5)
    snap = state.run_status(handle.run_id)
    assert snap["state"] == "done" and snap["result"]["ok"] is False
    assert snap["events"][-1]["type"] == "done" and snap["events"][-1]["ok"] is False


def test_fanout_parallel_and_isolated(tmp_path):
    good = FakeDriver("d1")
    bad = FakeDriver("d2", nodes=[{"type": "Button", "label": "Other", "rect": [0, 0, 10, 10]}])
    state = make_state(tmp_path, drivers=[good, bad])
    flows = write_flows(tmp_path)
    results = state.fanout("demo", ["d1", "d2"], flows=flows)
    by = {r.device_id: r for r in results}
    assert by["d1"].ok is True and by["d2"].ok is False
    assert len(good.taps) == 1


def test_fanout_busy_device_returned_as_failure(tmp_path):
    drv = FakeDriver("d1")
    state = make_state(tmp_path, drivers=[drv])
    flows = write_flows(tmp_path)
    lease = state.pool.acquire_sync("d1")
    try:
        res = state.fanout("demo", ["d1"], flows=flows)
        assert len(res) == 1 and res[0].ok is False and "正忙" in (res[0].error or "")
    finally:
        state.pool.release_sync(lease)


def test_fanout_no_devices(tmp_path):
    state = make_state(tmp_path, drivers=[FakeDriver()])
    assert state.fanout("demo", [], flows=str(tmp_path / "x.json")) == []


def test_wait_text(tmp_path):
    state = make_state(tmp_path)
    assert state.wait_text("fake-1", "Pickup 8", timeout=1) is True
    assert state.wait_text("fake-1", "NOPE", timeout=0.2) is False


def test_locate_and_tap_text(tmp_path):
    state = make_state(tmp_path)
    res = state.tap_text("fake-1", "Add To Cart")
    assert res.source == "tree"
    assert len(state.pool.drivers[0].taps) == 1
