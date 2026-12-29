"""tests/test_compat_aliases.py — JS 兼容别名层（host Node + Android prelude 同步）。"""
from __future__ import annotations

from pathlib import Path

import pytest

from phonectl.js_host import HostJsRunner, node_binary
from tests.test_js_host import _state

needs_node = pytest.mark.skipif(node_binary() is None, reason="需要 Node.js")


def test_alias_tables_present_in_host_compat_and_android_prelude():
    root = Path(__file__).resolve().parents[1]
    compat = (root / "runtime" / "js" / "compat_aliases.js").read_text(encoding="utf-8")
    kt = (root / "agents" / "android" / "app" / "src" / "main" / "java" / "io" / "phonectl" /
          "agent" / "JsRuntime.kt").read_text(encoding="utf-8")
    aliases = ["logd", "logi", "logw", "loge", "oge", "back", "home", "launchApp",
               "getPackageName", "setText", "inputText"]
    for name in aliases:
        assert f"function {name}(" in compat, f"host compat 缺 {name}"
        assert f"function {name}(" in kt, f"android prelude 缺 {name}"
    for name in ["findColor", "findMultiColor", "clickColor", "findImage", "toast"]:
        assert f"function {name}(" in kt, f"android prelude 缺 {name}"
        assert (f"function {name}(" in compat) or (name in ("findColor", "findMultiColor", "findImage",
                                                           "toast")), f"host 缺 {name}"
    # Android prelude 编译资产一致性（本机无 gradle 时仅文本断言，Android CI job 负责真编译）


@needs_node
def test_host_js_compat_aliases_work(tmp_path: Path):
    st, drv = _state(tmp_path)
    r = HostJsRunner(st, "fake-1", timeout=10).run(
        'logd("a"); logi("b"); toast("hello"); back(); home(); '
        'launchApp("com.demo.app"); setText("输入"); inputText("二"); '
        'var x = clickColor("#FAFFFF", 5); ({x: x, pos: screenSize()})')
    assert r["ok"] is True, r["error"]
    assert drv.pressed == ["BACK", "HOME"]
    assert drv.launched == ["com.demo.app"]
    assert drv.typed == ["输入", "二"]
    # FakeDriver 截图颜色约 (250..255,255,255)，findColor 命中后 tap 归一化
    assert len(drv.taps) == 1 and drv.taps[0][2] is True
    assert r["result"]["x"] is True
    assert any("[toast] hello" in ln for ln in r["logs"])


@needs_node
def test_host_getpackagename_not_supported_or_driver_method(tmp_path: Path):
    st, drv = _state(tmp_path)
    # FakeDriver 无 current_package → 明确 not_supported
    r = HostJsRunner(st, "fake-1", timeout=10).run("getPackageName()")
    assert r["ok"] is False and "not_supported" in (r["error"] or "")
    # 驱动提供方法时可用
    drv.current_package = lambda dev_id: "com.demo.app"  # type: ignore[attr-defined]
    r2 = HostJsRunner(st, "fake-1", timeout=10).run("getPackageName()")
    assert r2["ok"] is True and r2["result"] == "com.demo.app"
