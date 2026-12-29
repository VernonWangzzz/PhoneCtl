from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from phonectl.flows.schema import load_flows_file

ROOT = Path(__file__).resolve().parents[1]
EX = ROOT / "examples"


def test_examples_scripts_exist_and_syntax_ok():
    scripts = sorted((EX / "scripts").glob("*.js"))
    names = {p.name for p in scripts}
    assert {"hello.js", "settings_search.js", "color_find.js", "ocr_page.js", "file_roundtrip.js", "float_demo.js"} <= names
    node = shutil.which("node")
    if not node:
        pytest.skip("node 不可用")
    for p in scripts:
        r = subprocess.run([node, "--check", str(p)], capture_output=True, text=True, timeout=20)
        assert r.returncode == 0, f"{p.name}: {r.stderr}"
    # hello.js 的表达式能返回 2*a（用 node 模拟 params/console 运行）
    code = (
        "global.params={name:'Ada',a:21};"
        "const fs=require('fs');const src=fs.readFileSync(process.argv[1],'utf8');"
        "const r=eval(src);console.log('RESULT='+r);"
    )
    r = subprocess.run([node, "-e", code, str(EX / "scripts" / "hello.js")], capture_output=True, text=True, timeout=20)
    assert r.returncode == 0 and "RESULT=42" in r.stdout and "hello phone-ctl: Ada" in r.stdout


def test_examples_flows_validate_and_demo_readonly():
    for f in sorted((EX / "flows").glob("*.json")):
        flows = load_flows_file(f)
        assert flows, f
        for name, fl in flows.items():
            steps = fl.steps if hasattr(fl, "steps") else fl.get("steps", [])
            assert steps, f"{f.name}:{name} 无步骤"
    flows = load_flows_file(EX / "flows" / "demo.json")
    assert {"demo-observe", "android-settings", "ios-settings"} <= set(flows)
    demo = flows["demo-observe"]
    steps = demo.steps if hasattr(demo, "steps") else demo["steps"]
    joined = " ".join(str(s) for s in steps)
    assert "observe" in joined and "sleep" in joined and "log" in joined
    assert "launch" not in joined and "tap" not in joined and "type" not in joined


def test_examples_readme_lists_all():
    readme = (EX / "README.md").read_text(encoding="utf-8")
    for p in sorted((EX / "scripts").glob("*.js")):
        assert p.name in readme, f"README 缺少 {p.name}"
    for p in sorted((EX / "flows").glob("*.json")):
        assert p.name in readme, f"README 缺少 {p.name}"
    assert "phonectl run" in readme and "phonectl js" in readme
    # 检查 README 提到的示例流程键存在
    data = json.loads((EX / "flows" / "demo.json").read_text(encoding="utf-8"))
    for k in ("demo-observe", "android-settings", "ios-settings"):
        assert k in data and k in readme
