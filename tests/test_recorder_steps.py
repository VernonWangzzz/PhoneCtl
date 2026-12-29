"""tests/test_recorder_steps.py — make_step 与 Recorder 共用逻辑。"""
from __future__ import annotations

import pytest

from phonectl.flows.recorder import Recorder, make_step


def test_make_step_matches_recorder_output():
    rec = Recorder()
    rec.start()
    rec.record("tap", label="登录")
    rec.record("swipe", direction="up")
    assert rec.steps == [make_step("tap", label="登录"), make_step("swipe", direction="up")]
    assert make_step("tap", x=10.4, y=20.6) == {"op": "tapxy 10 21"}
    assert make_step("type", text="abc") == {"op": "type abc"}
    assert make_step("wait", text="完成", timeout=3) == {"op": "wait 完成 3"}
    assert make_step("launch", bundle="com.a") == {"op": "launch com.a"}
    assert make_step("observe") == {"op": "observe"}
    assert make_step("back") == {"op": "back"}
    with pytest.raises(ValueError):
        make_step("unknown")
