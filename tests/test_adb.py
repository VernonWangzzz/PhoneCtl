"""AdbDriver 解析/动作测试（用假 adb 脚本，不需要真机）。"""
from __future__ import annotations

import base64
import io
import os
import sys

import pytest
from PIL import Image

from phonectl.config import Config
from phonectl.devices.drivers.adb import AdbDriver
from phonectl.devices.drivers.base import DriverError
from phonectl.flows.engine import FlowEngine
from phonectl.flows.schema import parse_flow
from phonectl.perceive.chain import PerceiveChain
from phonectl.perceive.tree import TreePerceiver

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="假 adb 脚本依赖 POSIX shell")

XML = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy rotation="0">
  <node index="0" text="" resource-id="" class="android.widget.FrameLayout" bounds="[0,0][402,874]">
    <node index="1" text="Menu" resource-id="com.x:id/menu" class="android.widget.Button" bounds="[0,780][80,840]" />
    <node index="2" text="Add To Cart" resource-id="com.x:id/cart" class="android.widget.Button" bounds="[80,700][320,760]" />
    <node index="3" text="" resource-id="com.x:id/search" class="android.widget.EditText" content-desc="Search" bounds="[100,50][300,90]" />
    <node index="4" text="Pickup 8" resource-id="" class="android.widget.TextView" bounds="[20,80][220,110]" />
  </node>
</hierarchy>
UI hierchary dumped to: /dev/tty
"""

SCRIPT = r"""#!/bin/bash
if [ "$1" = "-s" ]; then shift 2; fi
echo "$*" >> "$ADB_LOG"
case "$*" in
  "devices -l") printf 'List of devices attached\nFAKE123 device product:panther model:Pixel_7 device:panther transport_id:1\nOTHER999 unauthorized usb:1 transport_id:2\n' ;;
  "shell wm size") echo "Physical size: 402x874" ;;
  "exec-out screencap -p") cat "$ADB_PNG" ;;
  "exec-out uiautomator dump /dev/tty") cat "$ADB_XML" ;;
  *) echo "OK" ;;
esac
"""


@pytest.fixture
def adb_env(tmp_path, monkeypatch):
    adb = tmp_path / "adb"
    adb.write_text(SCRIPT)
    adb.chmod(0o755)
    png = tmp_path / "screen.png"
    buf = io.BytesIO()
    Image.new("RGB", (402, 874), "white").save(buf, format="PNG")
    png.write_bytes(buf.getvalue())
    xml = tmp_path / "ui.xml"
    xml.write_text(XML)
    log = tmp_path / "adb.log"
    monkeypatch.setenv("ADB_LOG", str(log))
    monkeypatch.setenv("ADB_PNG", str(png))
    monkeypatch.setenv("ADB_XML", str(xml))
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path)
    drv = AdbDriver(cfg, adb=str(adb))
    return {"driver": drv, "log": log, "tmp": tmp_path, "cfg": cfg}


def calls(env):
    return env["log"].read_text().splitlines()


def test_list_devices_ready_and_offline(adb_env):
    devs = adb_env["driver"].list_devices()
    by = {d.id: d for d in devs}
    assert by["FAKE123"].state == "ready" and by["FAKE123"].name == "Pixel 7"
    assert by["FAKE123"].platform == "android"
    assert by["OTHER999"].state == "offline"


def test_observe_parses_nodes(adb_env):
    obs = adb_env["driver"].observe("FAKE123")
    assert obs.width == 402 and obs.height == 874
    labels = {n["label"] for n in obs.nodes}
    assert {"Menu", "Add To Cart", "Pickup 8"} <= labels
    assert "Pickup 8" in obs.screen_text
    cart = next(n for n in obs.nodes if n["label"] == "Add To Cart")
    assert cart["rect"] == [80, 700, 240, 60]


def test_screenshot(adb_env):
    png = adb_env["driver"].screenshot("FAKE123")
    assert png.startswith(b"\x89PNG")


def test_tap_swipe_normalized(adb_env):
    d = adb_env["driver"]
    d.tap("FAKE123", 0.5, 0.5)
    assert any("shell input tap 201 437" in c for c in calls(adb_env))
    d.tap("FAKE123", 10, 20, norm=False)
    assert any("shell input tap 10 20" in c for c in calls(adb_env))
    with pytest.raises(DriverError):
        d.tap("FAKE123", 2.0, 0.5)
    d.swipe("FAKE123", 0.5, 0.7, 0.5, 0.3, 300)
    assert any("shell input swipe 201 612 201 262 300" in c for c in calls(adb_env))


def test_type_ascii_and_unicode(adb_env):
    d = adb_env["driver"]
    d.type_text("FAKE123", "hi there")
    assert any("shell input text hi%sthere" in c for c in calls(adb_env))
    d.type_text("FAKE123", "冰美式")
    b64 = base64.b64encode("冰美式".encode()).decode()
    assert any("am broadcast -a ADB_INPUT_B64 --es msg " + b64 in c for c in calls(adb_env))


def test_press_and_launch(adb_env):
    d = adb_env["driver"]
    d.press("FAKE123", "home")
    d.press("FAKE123", "back")
    d.launch("FAKE123", "com.example.app")
    cs = calls(adb_env)
    assert any("shell input keyevent KEYCODE_HOME" in c for c in cs)
    assert any("shell input keyevent KEYCODE_BACK" in c for c in cs)
    assert any("shell monkey -p com.example.app" in c for c in cs)


def test_engine_runs_same_flow_on_android(adb_env):
    cfg = adb_env["cfg"]
    cfg.ensure_dirs()
    engine = FlowEngine(adb_env["driver"], PerceiveChain([TreePerceiver()]), cfg)
    flow = parse_flow({"name": "t", "steps": ["tap Menu", "wait Pickup 8 1", "observe"]})
    res = engine.run("FAKE123", flow)
    assert res.ok, res.error
    assert res.steps[0]["locate"]["source"] == "tree"
    assert any("shell input tap 40 810" in c for c in calls(adb_env))


def test_missing_adb_binary(tmp_path):
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path)
    d = AdbDriver(cfg, adb=str(tmp_path / "nope"))
    with pytest.raises(DriverError):
        d.list_devices()


def test_screenshot_jpeg_raw_path(monkeypatch):
    import struct

    drv = AdbDriver(adb="adb")
    w, h = 4, 2
    raw = struct.pack("<III", w, h, 1) + bytes([255, 0, 0, 255]) * (w * h)
    monkeypatch.setattr(drv, "_shell", lambda device_id, *a, **k: raw)
    jpg = drv.screenshot_jpeg("FAKE123")
    assert jpg[:2] == b"\xff\xd8" and len(jpg) > 50
