from __future__ import annotations

import json

import pytest

from phonectl.flows.schema import FlowError, load_flows_file, parse_flow


def flow(**kw):
    base = {"name": "t", "steps": ["tap Menu", "sleep 1"]}
    base.update(kw)
    return base


def test_parse_string_steps():
    f = parse_flow(flow(steps=["tap Menu", "tapxy 22 84", "wait Pickup 8", "type {{q}} @field"],
                        variables={"q": "Latte"}))
    assert f.steps[0].op == "tap" and f.steps[0].text == "Menu"
    assert f.steps[1].op == "tapxy" and f.steps[1].args == ["22", "84"]
    assert f.steps[2].op == "wait" and f.steps[2].args == ["Pickup", "8"]
    assert f.steps[3].op == "type" and f.steps[3].args[-1] == "@field"


def test_unknown_op_rejected():
    with pytest.raises(FlowError) as ei:
        parse_flow(flow(steps=["teleport home"]))
    assert "teleport" in str(ei.value)


def test_undeclared_variable_rejected():
    with pytest.raises(FlowError) as ei:
        parse_flow(flow(steps=["tap {{missing}}"]))
    assert "missing" in str(ei.value)


def test_extra_vars_allow_template():
    f = parse_flow(flow(steps=["tap {{q}}"]), extra_vars={"q": "Latte"})
    assert f.steps[0].text == "{{q}}"


def test_tapxy_requires_two_numbers():
    with pytest.raises(FlowError):
        parse_flow(flow(steps=["tapxy abc 84"]))


def test_dict_step_fields():
    f = parse_flow(flow(steps=[{"op": "tap Menu", "note": "切tab", "retry": {"times": 2, "interval": 0.1},
                                "on_error": "continue"}]))
    st = f.steps[0]
    assert st.note == "切tab" and st.retry.times == 2 and st.on_error == "continue"


def test_bad_dict_field_rejected():
    with pytest.raises(FlowError):
        parse_flow(flow(steps=[{"op": "tap Menu", "on_error": "explode"}]))


def test_flow_requires_name_and_steps():
    with pytest.raises(FlowError):
        parse_flow({"steps": ["tap x"]})
    with pytest.raises(FlowError):
        parse_flow({"name": "t", "steps": []})


def test_default_flows_load(tmp_path):
    path = __import__("pathlib").Path(__file__).resolve().parents[1] / "profiles" / "flows.json"
    flows = load_flows_file(path)
    assert {"ios-settings", "android-settings", "observe-only"} <= set(flows)
    assert flows["ios-settings"].steps[0].op == "launch"
    assert any(s.op == "tap" for s in flows["ios-settings"].steps)
