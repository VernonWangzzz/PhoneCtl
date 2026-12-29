"""tests/test_js_host.py — 主机侧 JS 运行时（Node 桥驱动本机设备）。"""
from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest

from phonectl.cli import main as cli_main
from phonectl.config import Config
from phonectl.devices.pool import DevicePool
from phonectl.js_host import HostJsError, HostJsRunner, node_binary
from phonectl.perceive.chain import PerceiveChain
from phonectl.perceive.tree import TreePerceiver
from phonectl.service import AppState
from tests.conftest import FakeDriver

needs_node = pytest.mark.skipif(node_binary() is None, reason="需要 Node.js（PHONECTL_NODE 或 PATH 里的 node）")


def _state(tmp_path: Path, drv: FakeDriver | None = None) -> tuple[AppState, FakeDriver]:
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path)
    cfg.ensure_dirs()
    drv = drv or FakeDriver("fake-1")
    st = AppState(cfg, pool=DevicePool([drv]), chain=PerceiveChain([TreePerceiver()]))
    st.refresh_devices()
    return st, drv


@needs_node
def test_host_js_result_params_logs_and_json_types(tmp_path: Path):
    st, _ = _state(tmp_path)
    r = HostJsRunner(st, "fake-1", timeout=10).run(
        'console.log("hi"); console.log("name=" + params.name); params.a * 2;',
        params={"a": 21, "name": "阿明"})
    assert r["ok"] is True and r["result"] == 42 and r["logs"] == ["hi", "name=阿明"]
    assert r["rpcs"] == 0 and r["duration_ms"] >= 0 and r["error"] is None
    r2 = HostJsRunner(st, "fake-1").run('var o = {x: 1, arr: [2, "三"]}; o;')
    assert r2["ok"] and r2["result"] == {"x": 1, "arr": [2, "三"]}
    # undefined → null（JSON 安全）；无 console 输出
    r3 = HostJsRunner(st, "fake-1").run('console.log("a\\nb"); undefined')
    assert r3["ok"] and r3["result"] is None and r3["logs"] == ["a\nb"]


@needs_node
def test_host_js_log_followed_by_rpc_does_not_hang(tmp_path: Path):
    """回归：log 行与 rpc 行同一块到达时，旧实现 select+文本流缓冲会丢行死等（flow-js 生成脚本踩到）。"""
    import time

    st, _ = _state(tmp_path)
    t0 = time.monotonic()
    r = HostJsRunner(st, "fake-1", timeout=5).run('console.log("a"); sleep(10); console.log("b"); 7;')
    assert r["ok"] is True, r["error"]
    assert r["result"] == 7 and r["logs"] == ["a", "b"] and r["rpcs"] == 1
    assert time.monotonic() - t0 < 3


@needs_node
def test_host_js_device_api_maps_to_driver(tmp_path: Path):
    st, drv = _state(tmp_path)
    script = r'''
var text0 = screenText();
console.log("screen=" + text0);
var hit = find({textContains: "Pickup"});
if (!hit) throw new Error("find failed");
if (!click({contains: "Menu"})) throw new Error("click failed");
if (!waitText("Add To Cart", 500)) throw new Error("waitText failed");
if (!clickText("Add To Cart", 500)) throw new Error("clickText failed");
if (find({text: "完全不存在的文案", className: "Button"}, 150) !== null) throw new Error("should miss");
if (clickText("不存在的按钮", 150)) throw new Error("clickText should miss");
text("你好");
press("back");
launch("com.example.app");
swipe(0.1, 0.2, 0.3, 0.4, 250);
longTap(0.5, 0.6, 400);
sleep(20);
var shot = screenshot();
var raw = "data:image/png;base64," + shot;
({hit: hit, screen: text0, shotLen: shot.length, apiTypes: [typeof ocr, typeof ocrText]})
'''
    r = HostJsRunner(st, "fake-1", timeout=20).run(script)
    assert r["ok"] is True, r["error"]
    res = r["result"]
    assert res["hit"]["value"] == "Pickup 8" and res["hit"]["rect"] == [20, 80, 200, 30]
    assert "Add To Cart" in res["screen"] and res["shotLen"] > 50
    assert res["apiTypes"] == ["function", "function"]
    assert r["logs"] and r["logs"][0].startswith("screen=")
    # driver 调用核对
    assert len(drv.taps) == 2
    assert drv.taps[0][0] == pytest.approx((0 + 80 / 2) / 402) and drv.taps[0][1] == pytest.approx((780 + 60 / 2) / 874)
    assert drv.taps[1][0] == pytest.approx((80 + 240 / 2) / 402) and drv.taps[1][1] == pytest.approx((700 + 60 / 2) / 874)
    assert all(t[2] is True for t in drv.taps)
    assert drv.typed == ["你好"] and drv.pressed == ["back"] and drv.launched == ["com.example.app"]
    assert drv.swipes[0] == (0.1, 0.2, 0.3, 0.4, 250, True)
    assert drv.swipes[1] == (0.5, 0.6, 0.5, 0.6, 400, True)
    # screenshot 返回合法 PNG base64
    st2, _ = _state(tmp_path / "s2")
    r_png = HostJsRunner(st2, "fake-1").run("screenshot()")
    assert r_png["ok"] and base64.b64decode(r_png["result"]).startswith(b"\x89PNG")


@needs_node
def test_host_js_errors_timeout_and_missing_node(tmp_path: Path):
    st, _ = _state(tmp_path)
    r = HostJsRunner(st, "fake-1").run('console.log("before"); throw new Error("boom");')
    assert r["ok"] is False and "boom" in (r["error"] or "") and r["logs"] == ["before"]
    r_syn = HostJsRunner(st, "fake-1").run("function ( {")
    assert r_syn["ok"] is False and r_syn["error"]
    # 选择器未命中：find(...,150) → null；clickText(...,150) → false
    r_miss = HostJsRunner(st, "fake-1", timeout=10).run(
        '({hit: find({textContains: "没有这个"}, 150), clicked: clickText("没有这个", 150)})')
    assert r_miss["ok"] and r_miss["result"] == {"hit": None, "clicked": False}
    # 死循环由 Python 侧超时杀 node
    r_tmo = HostJsRunner(st, "fake-1", timeout=0.8).run("while (true) {}")
    assert r_tmo["ok"] is False and (r_tmo["error"] or "").startswith("timeout")
    assert r_tmo["duration_ms"] < 2500
    with pytest.raises(HostJsError) as e:
        HostJsRunner(st, "fake-1", node="/nonexistent/node-binary").run("1")
    assert e.value.code == "node_not_found"


@needs_node
def test_host_js_cli_source_file_params_json_and_errors(tmp_path: Path, capsys, monkeypatch):
    monkeypatch.setenv("PHONECTL_DATA", str(tmp_path / "data"))
    st, _ = _state(tmp_path)
    monkeypatch.setattr("phonectl.cli._make_state", lambda cfg: st)
    rc = cli_main(["host-js", "--device", "fake-1", "--source",
                   'console.log("cli"); params.x + 1;', "--params", '{"x": 41}', "--json"])
    assert rc == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0] == "[log] cli"
    data = json.loads("\n".join(out.splitlines()[1:]))
    assert data["ok"] and data["result"] == 42 and data["logs"] == ["cli"]
    # --file 文本模式
    f = tmp_path / "s.js"
    f.write_text('clickText("Add To Cart"); "clicked";', encoding="utf-8")
    rc = cli_main(["host-js", "--device", "fake-1", "--file", str(f)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "ok result=\"clicked\"" in out and "rpcs=" in out
    # 失败返回码 1；非法 params/缺脚本返回码 2
    rc = cli_main(["host-js", "--device", "fake-1", "--source", 'throw new Error("bad")'])
    assert rc == 1 and "bad" in capsys.readouterr().err
    rc = cli_main(["host-js", "--device", "fake-1", "--source", "1", "--params", "{notjson"])
    assert rc == 2 and "--params" in capsys.readouterr().err
    rc = cli_main(["host-js", "--device", "fake-1", "--file", str(tmp_path / "missing.js")])
    assert rc == 2 and "读取脚本失败" in capsys.readouterr().err


@needs_node
def test_host_js_compat_color_and_image_apis(tmp_path: Path):
    import io
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (40, 30), (250, 255, 255))
    d = ImageDraw.Draw(img)
    d.rectangle([5, 6, 14, 15], fill=(255, 0, 0))
    d.line([7, 8, 12, 13], fill=(0, 0, 0), width=2)
    tpl = img.crop((5, 6, 15, 16))
    buf, tbuf = io.BytesIO(), io.BytesIO()
    img.save(buf, format="PNG"); tpl.save(tbuf, format="PNG")
    png = buf.getvalue(); tb64 = base64.b64encode(tbuf.getvalue()).decode()

    class ShotDriver(FakeDriver):
        def screenshot(self, device_id: str) -> bytes:
            return png

    st, drv = _state(tmp_path, ShotDriver("fake-1", width=40, height=30))
    script = r"""
var c = findColor("#FF0000", 10);
if (!c) throw new Error("findColor miss");
if (!clickColor("#FF0000", 10)) throw new Error("clickColor fail");
var m = findMultiColor([{color:"#FF0000", dx:0, dy:0}, {color:"#FFFFFF", dx:10, dy:0}], 10);
var im = findImage(params.tpl, 0.9);
if (!im) throw new Error("findImage miss");
({c: c, m: m, im: im})
"""
    r = HostJsRunner(st, "fake-1", timeout=15).run(script, params={"tpl": tb64})
    assert r["ok"] is True, r["error"]
    res = r["result"]
    assert res["c"]["x"] == 5 and res["c"]["y"] == 6 and res["c"]["color"] == "#FF0000"
    assert res["m"]["found"] is True and res["m"]["x"] == 5 and res["m"]["y"] == 6
    assert res["im"]["found"] is True and res["im"]["x"] == 5 and res["im"]["y"] == 6
    assert len(drv.taps) == 1
    # 不存在颜色 → null；坏参数 → 明确错误
    r2 = HostJsRunner(st, "fake-1", timeout=10).run('({a: findColor("#00FF00", 5), b: findColor("bad", 5)})')
    assert r2["ok"] is False and "bad_params" in (r2["error"] or "")
