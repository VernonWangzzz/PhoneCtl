"""tests/test_js_types.py — runtime/js/phonectl.d.ts 与 Android Agent JS 桥一致性校验。"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DTS = ROOT / "runtime" / "js" / "phonectl.d.ts"
JSRUNTIME_KT = ROOT / "agents" / "android" / "app" / "src" / "main" / "java" / "io" / "phonectl" / "agent" / "JsRuntime.kt"


def _kt() -> str:
    return JSRUNTIME_KT.read_text(encoding="utf-8")


def _bridge_methods() -> list[str]:
    """从 JsRuntime.kt 的 `interface JsHost { ... }` 解析所有桥方法名。"""
    src = _kt()
    m = re.search(r"interface JsHost \{(.*?)\n\}", src, re.S)
    assert m, "未找到 JsHost 接口"
    return re.findall(r"fun\s+(\w+)\s*\(", m.group(1))


def _prelude_functions() -> list[str]:
    """从 JsRuntime.kt 的 JS_PRELUDE 解析所有全局函数名。"""
    src = _kt()
    m = re.search(r'JS_PRELUDE\s*=\s*"""(.*?)"""', src, re.S)
    assert m, "未找到 JS_PRELUDE"
    return re.findall(r"^function\s+(\w+)\s*\(", m.group(1), re.M)


def _dts_interface_block(name: str) -> str:
    src = DTS.read_text(encoding="utf-8")
    m = re.search(rf"interface {name} \{{(.*?)\n\}}", src, re.S)
    assert m, f"d.ts 缺少 interface {name}"
    return m.group(1)


def test_dts_covers_all_js_host_bridge_methods():
    methods = _bridge_methods()
    assert len(methods) >= 25, methods
    block = _dts_interface_block("PhonectlDeviceBridge")
    missing = [m for m in methods if not re.search(rf"\b{m}\s*\(", block)]
    assert not missing, f"d.ts 缺少 device 桥方法: {missing}"


def test_dts_covers_all_prelude_global_functions():
    fns = _prelude_functions()
    assert len(fns) >= 25, fns
    src = DTS.read_text(encoding="utf-8")
    missing = [f for f in fns if f"declare function {f}(" not in src]
    assert not missing, f"d.ts 缺少全局便捷函数声明: {missing}"
    # 关键类型声明存在
    for name in ("PhonectlParams", "PhonectlNodeSelector", "PhonectlNode", "PhonectlColorHit",
                 "PhonectlColorOffset", "PhonectlOcrBlock", "PhonectlImageHit", "PhonectlFileEntry",
                 "PhonectlFloatButton"):
        assert f"interface {name}" in src, name
    assert "declare const params:" in src and "declare const device:" in src
    # 选择器别名都在
    sel = _dts_interface_block("PhonectlNodeSelector")
    for field in ("text", "textContains", "contains", "text_contains", "textMatches", "regex", "text_matches",
                  "desc", "descContains", "id", "className", "class", "clickable", "enabled", "visible",
                  "excludeText", "exclude_text"):
        assert re.search(rf"\b{field}\?\s*:", sel), f"选择器缺少字段 {field}"



def test_tsc_typecheck_dts_and_examples_if_available():
    """有 TypeScript 编译器时跑真实类型检查（PHONECTL_TSC 或 PATH 里的 tsc；CI 没装则 skip）。"""
    tsc = os.environ.get("PHONECTL_TSC") or shutil.which("tsc")
    if not tsc:
        pytest.skip("tsc 未安装（可用 PHONECTL_TSC=/path/to/tsc 指定）")
    r0 = subprocess.run([tsc, "--noEmit", "--strict", "--target", "ES5", "--lib", "ES5", str(DTS)],
                        capture_output=True, text=True, timeout=120)
    assert r0.returncode == 0, r0.stdout + r0.stderr
    examples = [str(p) for p in sorted((ROOT / "examples" / "scripts").glob("*.js"))]
    assert examples
    for lib in ("ES5", "ES5,DOM"):
        r = subprocess.run([tsc, "--noEmit", "--allowJs", "--checkJs", "--target", "ES5", "--lib", lib,
                            "--skipLibCheck", str(DTS), *examples],
                           capture_output=True, text=True, timeout=120)
        assert r.returncode == 0, f"lib={lib}\n{r.stdout}\n{r.stderr}"
