"""tests/test_flow_jsgen.py — 流程/录制 → 主机侧 JS 生成（phonectl flow-js）与 host-js 端到端执行。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from phonectl.cli import main as cli_main
from phonectl.config import Config
from phonectl.devices.pool import DevicePool
from phonectl.flows.engine import LOGBOX_TAP
from phonectl.flows.jsgen import JSGenError, flow_to_js
from phonectl.flows.schema import parse_flow
from phonectl.js_host import HostJsRunner, node_binary
from phonectl.perceive.chain import PerceiveChain
from phonectl.perceive.tree import TreePerceiver
from phonectl.service import AppState
from tests.conftest import FakeDriver

needs_node = pytest.mark.skipif(node_binary() is None, reason="需要 Node.js（PHONECTL_NODE 或 PATH 里的 node）")


def _flow(**kw):
    data = {
        "name": "demo",
        "description": "演示",
        "variables": {"label": "登录", "app": "com.example.app"},
        "steps": [
            "log 开始 {{label}}",
            "sleep 0",
            "launch {{app}}",
            "tap {{label}}",
            "tapxy 100 200",
            "type 你好",
            "type 搜索词 @field",
            "wait Pickup 1",
            "expect Pickup",
            "observe Pickup",
            "swipe up",
            "back",
            "logbox",
        ],
    }
    data.update(kw)
    return parse_flow(data)


def _js_strings(js: str) -> list[str]:
    return [ln.strip() for ln in js.splitlines()]


def test_flow_to_js_maps_ops_and_variables():
    js = flow_to_js(_flow())
    assert "target=host" in js and "流程: demo" in js
    assert 'var _VARS = {"label": "登录", "app": "com.example.app"};' in js
    assert "if (typeof params === 'object' && params)" in js
    assert '_v("label")' in js and '_v("app")' in js
    assert 'console.log("开始 " + _v("label"));' in js or 'console.log(("开始 " + _v("label")));' in js
    assert "sleep(0);" in js
    assert 'launch(_v("app"));' in js and "sleep(1000);" in js
    assert '_click(_v("label"));' in js
    assert "var sz = screenSize();" in js and "tap(x / sz.width, y / sz.height);" in js
    assert 'text("你好");' in js and '_typeField("搜索词");' in js
    assert '_wait("Pickup", 1000)' in js
    assert 'if (!_has("Pickup"))' in js
    assert 'console.log("文本: " + String(screenText() || "").slice(0, 80));' in js
    # swipe 引擎同款归一化向量
    assert "swipe(0.5, 0.72, 0.5, 0.32, 300);" in js
    assert 'press("back");' in js and "sleep(600);" in js
    assert f"tap({LOGBOX_TAP[0]}, {LOGBOX_TAP[1]});" in js


def test_flow_to_js_retry_on_error_and_errors():
    fl = parse_flow({
        "name": "r",
        "steps": [
            {"op": "tap 登录", "retry": {"times": 2, "interval": 0.5}},
            {"op": "expect 失败目标", "on_error": "continue"},
        ],
    })
    js = flow_to_js(fl)
    assert "_retry(2, 500, function () {" in js
    assert "[warn] 第 2 步失败已跳过" in js
    # click_image 生成期直接报错
    bad = parse_flow({"name": "b", "steps": ["click_image logo.png"]})
    with pytest.raises(JSGenError) as e:
        flow_to_js(bad)
    assert "第 1 步" in str(e.value) and "click_image" in str(e.value)
    # swipe 方向非字面量
    bad2 = parse_flow({"name": "s", "variables": {"d": "up"}, "steps": ["swipe {{d}}"]})
    with pytest.raises(JSGenError):
        flow_to_js(bad2)


def _state(tmp_path: Path, nodes=None) -> tuple[AppState, FakeDriver]:
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path)
    cfg.ensure_dirs()
    drv = FakeDriver("fake-1", nodes=nodes)
    st = AppState(cfg, pool=DevicePool([drv]), chain=PerceiveChain([TreePerceiver()]))
    st.refresh_devices()
    return st, drv


NODES = [
    {"type": "Button", "label": "登录", "rect": [0, 780, 80, 60]},
    {"type": "TextField", "label": "Search", "value": "", "rect": [50, 700, 100, 40]},
    {"type": "StaticText", "value": "Pickup 8", "rect": [20, 80, 200, 30]},
    {"type": "StaticText", "label": "Console", "value": "info", "rect": [200, 400, 100, 30]},
]


@needs_node
def test_generated_js_runs_end_to_end_on_host_runner(tmp_path: Path):
    st, drv = _state(tmp_path, NODES)
    js = flow_to_js(_flow())
    r = HostJsRunner(st, "fake-1", timeout=20).run(js)
    assert r["ok"] is True, r["error"]
    # taps: 登录按钮、tapxy、TextField、logbox
    assert len(drv.taps) == 4, drv.taps
    assert drv.taps[0][0] == pytest.approx(40 / 402) and drv.taps[0][1] == pytest.approx(810 / 874)
    assert drv.taps[1][0] == pytest.approx(100 / 402) and drv.taps[1][1] == pytest.approx(200 / 874)
    assert drv.taps[2][0] == pytest.approx(100 / 402) and drv.taps[2][1] == pytest.approx(720 / 874)
    assert drv.taps[3][0] == pytest.approx(LOGBOX_TAP[0]) and drv.taps[3][1] == pytest.approx(LOGBOX_TAP[1])
    assert all(t[2] is True for t in drv.taps)
    assert drv.launched == ["com.example.app"]
    assert drv.typed == ["你好", "搜索词"]
    assert drv.swipes and drv.swipes[0][:4] == (0.5, 0.72, 0.5, 0.32)
    assert drv.pressed == ["back"]
    assert any(ln.startswith("开始 登录") for ln in r["logs"])
    assert any(ln.startswith("文本: ") for ln in r["logs"])
    # params 覆盖变量
    r2 = HostJsRunner(st, "fake-1", timeout=20).run(
        flow_to_js(_flow(steps=["launch {{app}}", "log {{label}}"])), params={"app": "com.other", "label": "盖"})
    assert r2["ok"] is True, r2["error"]
    assert drv.launched[-1] == "com.other" and r2["logs"][-1] == "盖"
    # screenSize 新 API
    sz = HostJsRunner(st, "fake-1").run("screenSize()")
    assert sz["ok"] and sz["result"] == {"width": 402, "height": 874}
    # 失败路径：expect 不命中 / wait 超时 / 点不到
    for steps, needle in ((["expect 不存在的字"], "expect 失败"),
                          (["wait 不存在的字 0.2"], "wait 超时"),
                          (["tap 不存在的字"], "点不到")):
        rr = HostJsRunner(st, "fake-1", timeout=10).run(flow_to_js(_flow(steps=steps)))
        assert rr["ok"] is False and needle in (rr["error"] or ""), rr


@needs_node
def test_generated_js_retry_and_on_error_continue(tmp_path: Path):
    st, _drv = _state(tmp_path, NODES)
    js = flow_to_js(parse_flow({
        "name": "r",
        "steps": [
            {"op": "expect 不存在的字", "on_error": "continue"},
            {"op": "tap 不存在", "retry": {"times": 1, "interval": 0.1}},
            {"op": "log 继续执行"},
        ],
    }))
    r = HostJsRunner(st, "fake-1", timeout=10).run(js)
    assert r["ok"] is False and "点不到" in (r["error"] or "")
    assert any("第 1 步失败已跳过" in ln for ln in r["logs"])
    # on_error=continue 不中断后续步骤
    js2 = flow_to_js(parse_flow({
        "name": "r2", "steps": [{"op": "expect 不存在的字", "on_error": "continue"}, "log 到达结尾"]}))
    r2 = HostJsRunner(st, "fake-1", timeout=10).run(js2)
    assert r2["ok"] is True and "到达结尾" in r2["logs"]


@needs_node
def test_flow_js_cli_print_out_json_and_errors(tmp_path: Path, capsys, monkeypatch):
    monkeypatch.setenv("PHONECTL_DATA", str(tmp_path / "data"))
    flows = tmp_path / "flows.json"
    flows.write_text(json.dumps({
        "_说明": "注释",
        "demo": {"description": "演示", "variables": {"label": "登录"}, "steps": ["tap {{label}}", "log ok"]},
        "bad": {"steps": ["click_image a.png"]},
    }, ensure_ascii=False), encoding="utf-8")
    rc = cli_main(["flow-js", "--flow", "demo", "--flows", str(flows)])
    out = capsys.readouterr().out
    assert rc == 0 and '"label": "登录"' in out and "_click(_v(\"label\"));" in out
    # --out 写文件 + --json 摘要（不把源码塞进 json）
    target = tmp_path / "demo.js"
    rc2 = cli_main(["flow-js", "--flow", "demo", "--flows", str(flows), "--out", str(target), "--json"])
    d = json.loads(capsys.readouterr().out)
    assert rc2 == 0 and d["out"] == str(target) and d["chars"] > 100 and "source" not in d
    assert target.read_text(encoding="utf-8").startswith("// 由 phone-ctl flow-js 生成")
    # stdout --json 模式包含 source
    rc3 = cli_main(["flow-js", "--flow", "demo", "--flows", str(flows), "--json"])
    d3 = json.loads(capsys.readouterr().out)
    assert rc3 == 0 and d3["source"].startswith("// 由 phone-ctl flow-js 生成") and d3["out"] is None
    # 不支持的步骤 → rc 2 + stderr
    rc4 = cli_main(["flow-js", "--flow", "bad", "--flows", str(flows)])
    cap = capsys.readouterr()
    assert rc4 == 2 and "click_image" in cap.err and cap.out == ""
    # 流程不存在 → rc 2
    rc5 = cli_main(["flow-js", "--flow", "nope", "--flows", str(flows)])
    assert rc5 == 2 and "找不到流程" in capsys.readouterr().err
