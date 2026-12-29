from __future__ import annotations

import json

import pytest

from phonectl.config import Config
from phonectl.evidence.session import load_run
from phonectl.flows.engine import FlowEngine, render
from phonectl.flows.schema import FlowError, parse_flow
from phonectl.perceive.chain import PerceiveChain
from phonectl.perceive.tree import TreePerceiver
from tests.conftest import FakeDriver


def make_cfg(tmp_path):
    return Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path)


def make_engine(tmp_path):
    return FlowEngine(FakeDriver(), PerceiveChain([TreePerceiver()]), make_cfg(tmp_path))


def test_render_variables():
    assert render("{{a}}-{{b}}", {"a": "1", "b": "2"}) == "1-2"
    with pytest.raises(FlowError):
        render("{{nope}}", {})


def test_run_ok_and_evidence(tmp_path):
    engine = make_engine(tmp_path)
    flow = parse_flow({
        "name": "t",
        "variables": {"bundle": "com.x"},
        "steps": ["launch {{bundle}}", "tap Menu", "wait Pickup 8 1", "observe"],
    })
    res = engine.run("fake-1", flow)
    assert res.ok, res.error
    assert [s["op"] for s in res.steps] == ["launch", "tap", "wait", "observe"]
    out = tmp_path / "runs" / res.run_id
    doc = load_run(out)
    assert doc["meta"]["flow"] == "t" and doc["meta"]["ok"] is True
    assert len(doc["entries"]) == 4
    assert doc["entries"][1]["locate"]["source"] == "tree"
    obs_entry = doc["entries"][3]
    assert obs_entry["screenshot"] and (out / obs_entry["screenshot"]).exists()
    report = (out / "report.md").read_text()
    assert "通过" in report and "observe" in report


def test_expect_failure_stops_and_records(tmp_path):
    engine = make_engine(tmp_path)
    flow = parse_flow({"name": "t", "steps": ["tap Menu", "expect NOPE", "observe"]})
    res = engine.run("fake-1", flow)
    assert res.ok is False and "expect" in (res.error or "")
    assert len(res.steps) == 2
    doc = load_run(tmp_path / "runs" / res.run_id)
    assert doc["meta"]["ok"] is False
    last = doc["entries"][-1]
    assert last["verdict"] == "FAIL" and last["screenshot"]
    assert "失败步骤" in (tmp_path / "runs" / res.run_id / "report.md").read_text()


def test_on_error_continue(tmp_path):
    engine = make_engine(tmp_path)
    flow = parse_flow({"name": "t", "steps": [
        {"op": "expect NOPE", "on_error": "continue"}, "observe"]})
    res = engine.run("fake-1", flow)
    assert res.ok is True
    assert res.steps[0]["verdict"] == "FAIL" and res.steps[1]["verdict"] == "ok"


def test_retry_attempts_count(tmp_path):
    drv = FakeDriver()
    calls = {"n": 0}
    orig = drv.observe

    def counting(device_id):
        calls["n"] += 1
        return orig(device_id)

    drv.observe = counting
    engine = FlowEngine(drv, PerceiveChain([TreePerceiver()]), make_cfg(tmp_path))
    flow = parse_flow({"name": "t", "steps": [
        {"op": "expect NOPE", "retry": {"times": 2, "interval": 0}}]})
    res = engine.run("fake-1", flow)
    assert res.ok is False and calls["n"] == 3


def test_tapxy_normalizes(tmp_path):
    drv = FakeDriver()
    engine = FlowEngine(drv, PerceiveChain([TreePerceiver()]), make_cfg(tmp_path))
    flow = parse_flow({"name": "t", "steps": ["tapxy 22 84"]})
    res = engine.run("fake-1", flow)
    assert res.ok
    x, y, norm = drv.taps[0]
    assert norm and abs(x - 22 / 402) < 1e-4 and abs(y - 84 / 874) < 1e-4
    assert res.steps[0]["locate"]["source"] == "xy"


def test_tapxy_out_of_range_fails(tmp_path):
    engine = make_engine(tmp_path)
    flow = parse_flow({"name": "t", "steps": ["tapxy 999 84"]})
    assert engine.run("fake-1", flow).ok is False


def test_type_field_taps_field_first(tmp_path):
    drv = FakeDriver(nodes=[
        {"type": "TextField", "label": "Search", "rect": [100, 50, 200, 40]},
    ])
    engine = FlowEngine(drv, PerceiveChain([TreePerceiver()]), make_cfg(tmp_path))
    flow = parse_flow({"name": "t", "variables": {"q": "Latte"}, "steps": ["type {{q}} @field"]})
    res = engine.run("fake-1", flow)
    assert res.ok
    assert drv.typed == ["Latte"]
    x, y, norm = drv.taps[0]
    assert abs(x - 0.4975) < 0.01 and abs(y - (70 / 874)) < 0.01


def test_type_field_missing_fails(tmp_path):
    drv = FakeDriver(nodes=[{"type": "Button", "label": "x", "rect": [0, 0, 10, 10]}])
    engine = FlowEngine(drv, PerceiveChain([TreePerceiver()]), make_cfg(tmp_path))
    flow = parse_flow({"name": "t", "steps": ["type hello @field"]})
    res = engine.run("fake-1", flow)
    assert res.ok is False and drv.typed == []


def test_logbox_skips_when_absent_and_taps_when_present(tmp_path):
    drv = FakeDriver()
    engine = FlowEngine(drv, PerceiveChain([TreePerceiver()]), make_cfg(tmp_path))
    flow = parse_flow({"name": "t", "steps": ["logbox"]})
    res = engine.run("fake-1", flow)
    assert res.ok and drv.taps == []
    assert "跳过" in res.steps[0]["detail"]

    drv2 = FakeDriver(nodes=[{"type": "StaticText", "label": "LogBox Warning", "rect": [0, 780, 402, 50]}])
    engine2 = FlowEngine(drv2, PerceiveChain([TreePerceiver()]), make_cfg(tmp_path))
    res2 = engine2.run("fake-1", parse_flow(flow.model_dump()))
    assert res2.ok and len(drv2.taps) == 1
    x, y, _ = drv2.taps[0]
    assert abs(x - 0.9154) < 1e-4 and abs(y - 0.929) < 1e-4


def test_wait_timeout(tmp_path):
    drv = FakeDriver(nodes=[{"type": "Button", "label": "Menu", "rect": [0, 0, 10, 10]}])
    engine = FlowEngine(drv, PerceiveChain([TreePerceiver()]), make_cfg(tmp_path))
    flow = parse_flow({"name": "t", "steps": ["wait NOPE 0.3"]})
    res = engine.run("fake-1", flow)
    assert res.ok is False and "超时" in res.steps[0]["detail"]


def test_observe_with_expectation(tmp_path):
    engine = make_engine(tmp_path)
    flow = parse_flow({"name": "t", "steps": ["observe Menu"]})
    assert engine.run("fake-1", flow).ok is True
    flow2 = parse_flow({"name": "t", "steps": ["observe NOPE"]})
    assert engine.run("fake-1", flow2).ok is False
