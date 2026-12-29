"""tests/test_hid_smoke_tool.py — hid-smoke CLI 基本行为（无硬件）。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "hid-smoke.py"


def test_hid_smoke_help_and_no_config(tmp_path):
    env = dict(os.environ, PHONECTL_DATA=str(tmp_path / "data"), PYTHONPATH=str(ROOT))
    p = subprocess.run([sys.executable, str(TOOL), "--help"], capture_output=True, text=True,
                       env=env, timeout=20)
    assert p.returncode == 0 and "PHONECTL_HID_DEVICES" not in p.stderr
    env2 = dict(env)
    env2.pop("PHONECTL_HID_DEVICES", None)
    p2 = subprocess.run([sys.executable, str(TOOL), "--json"], capture_output=True, text=True,
                        env=env2, timeout=20)
    assert p2.returncode == 2 and "未配置" in p2.stderr


def test_hid_smoke_readonly_static_capture(tmp_path):
    import base64

    jpeg = b"\xff\xd8\xff\xe0fake\xff\xd9"
    env = dict(os.environ, PHONECTL_DATA=str(tmp_path / "data"), PYTHONPATH=str(ROOT),
               PHONECTL_HID_DEVICES=json.dumps({"UDID-L": {
                   "port": "/dev/fake",
                   "capture": {"kind": "static", "frame_b64": base64.b64encode(jpeg).decode()}}}))
    # 注入 FakeTransport 不方便跨进程；用 pty 模拟器 + 环境变量不行（需要 pyserial）。
    # 这里只验证配置解析/设备查找：无 pyserial 时 status 失败但截图/尺寸步骤仍能产出报告。
    p = subprocess.run([sys.executable, str(TOOL), "--device", "UDID-L", "--json",
                        "--shot", str(tmp_path / "shot.jpg")],
                       capture_output=True, text=True, env=env, timeout=30)
    data = json.loads(p.stdout)
    assert data["device_id"] == "UDID-L"
    steps = {s["step"]: s for s in data["steps"]}
    assert steps["screenshot"]["ok"] is True
    assert (tmp_path / "shot.jpg").read_bytes() == jpeg
    # 未安装 pyserial/无真串口时 status 失败属预期，不要求返回 0
    assert "status" in steps
