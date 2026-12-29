"""tests/test_wda_observe_submit.py — WDA observe 保留 value 与 type_text submit 映射。"""
from __future__ import annotations

from phonectl.config import Config
from phonectl.devices.drivers.wda import WdaDriver


class FakeClient:
    def __init__(self):
        self.calls = []

    def call(self, tool, args=None, timeout=None):
        self.calls.append((tool, dict(args or {})))
        if tool == "observe":
            return {"nodes": [
                {"type": "TextField", "label": "收件人：", "name": "To:", "value": "13800138000",
                 "rect": [30, 142, 347, 48]},
                {"type": "TextField", "label": "信息", "name": "messageBodyField",
                 "rect": [79, 488, 263, 41]},
            ], "viewport": {"width": 402, "height": 874}}
        return {"ok": True, "action_executed": True}


def _ready_driver(tmp_path):
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path)
    d = WdaDriver(cfg, udid="UDID")
    d._ready = True
    c = FakeClient()
    d.client = c
    return d, c


def test_wda_observe_screen_text_includes_field_value(tmp_path):
    d, c = _ready_driver(tmp_path)
    obs = d.observe("UDID")
    assert "收件人：[13800138000]" in obs.screen_text
    assert c.calls[0][0] == "observe"


def test_wda_type_text_submit_maps_to_typing_flag(tmp_path):
    d, c = _ready_driver(tmp_path)
    d.type_text("UDID", "13800138000", submit=True)
    tool, args = c.calls[-1]
    assert tool == "type_text" and args["text"] == "13800138000"
    assert args["submit"] is True and args["verify"] is True
    d.type_text("UDID", "hello")
    tool, args = c.calls[-1]
    assert "submit" not in args and args["text"] == "hello"


def test_wda_press_home_verifies_foreground(tmp_path):
    d, c = _ready_driver(tmp_path)
    d.press("UDID", "home")
    tool, args = c.calls[-1]
    assert tool == "press_button" and args == {"name": "home", "verify": True}
