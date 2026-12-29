from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from phonectl.devices.drivers.base import DriverError
from phonectl.devices.drivers.pc import PcDriver


def make_runner(calls: list, *, fail_on: str | None = None, png: bytes = b"\x89PNG\r\n\x1a\nfakepng"):
    def runner(cmd: list[str]) -> str:
        calls.append(cmd)
        if fail_on and cmd[0] == fail_on:
            raise DriverError(f"{fail_on} failed")
        if cmd[0] == "osascript" and len(cmd) >= 4 and "NSScreen" in cmd[-1]:
            return json.dumps({"x": 0, "y": 0, "w": 1000, "h": 500})
        if cmd[0] == "screencapture":
            Path(cmd[-1]).write_bytes(png)
            return ""
        return ""
    return runner


@pytest.mark.skipif(sys.platform != "darwin", reason="PcDriver 依赖 macOS screencapture/osascript")
def test_pc_driver_calls_and_permission_hints(tmp_path: Path):
    calls: list = []
    drv = PcDriver(runner=make_runner(calls))
    devs = drv.list_devices()
    assert len(devs) == 1 and devs[0].id == "pc-main" and devs[0].platform == "pc"
    assert devs[0].state == "ready" and devs[0].meta["width"] == 1000 and devs[0].meta["height"] == 500
    assert drv.screen_size("pc-main") == (1000, 500)
    # 缓存：第二次不重复 osascript bounds
    n_before = len([c for c in calls if "NSScreen" in " ".join(c)])
    assert drv.screen_size("pc-main") == (1000, 500)
    assert len([c for c in calls if "NSScreen" in " ".join(c)]) == n_before
    with pytest.raises(DriverError):
        drv.screen_size("pc-other")
    obs = drv.observe("pc-main")
    assert obs.width == 1000 and obs.height == 500 and obs.nodes == [] and obs.screen_text == ""
    # 归一化 tap → 像素坐标
    drv.tap("pc-main", 0.5, 0.25, norm=True)
    js = calls[-1][-1]
    assert "CGEventCreateMouseEvent" in js and "x:500" in js and "y:125" in js
    drv.tap("pc-main", 10, 20, norm=False)
    js2 = calls[-1][-1]
    assert "x:10" in js2 and "y:20" in js2
    # drag / swipe
    drv.swipe("pc-main", 0.1, 0.1, 0.9, 0.9, norm=True)
    jsd = calls[-1][-1]
    assert "CGEventCreateMouseEvent" in jsd and "x:100" in jsd and "y:50" in jsd and "x:900" in jsd
    # type_text：剪贴板 + Cmd+V
    drv.type_text("pc-main", "hello")
    jst = calls[-1][-1]
    assert "NSPasteboard" in jst and 'hello' in jst and 'keystroke("v"' in jst
    # press 键码
    drv.press("pc-main", "enter")
    assert "keyCode(36)" in calls[-1][-1]
    drv.press("pc-main", "escape")
    assert "keyCode(53)" in calls[-1][-1]
    with pytest.raises(DriverError):
        drv.press("pc-main", "f13")
    # launch
    drv.launch("pc-main", "Safari")
    assert calls[-1] == ["open", "-a", "Safari"]
    drv.launch("pc-main", "/Applications/Safari.app")
    assert calls[-1] == ["open", "/Applications/Safari.app"]
    # 截图 PNG（假 runner 写文件）/ JPEG 转换
    png = drv.screenshot("pc-main")
    assert png.startswith(b"\x89PNG")
    png_path = tmp_path / "valid.png"
    from PIL import Image

    Image.new("RGB", (40, 30), (200, 10, 10)).save(png_path, format="PNG")
    valid_png = png_path.read_bytes()
    drv2 = PcDriver(runner=make_runner([], png=valid_png))
    assert drv2.screenshot("pc-main") == valid_png
    jpeg = drv2.screenshot_jpeg("pc-main", 60)
    assert jpeg[:2] == b"\xff\xd8" and len(jpeg) > 100
    # 权限失败提示
    bad_shot = PcDriver(runner=make_runner([], fail_on="screencapture"))
    with pytest.raises(DriverError) as e:
        bad_shot.screenshot("pc-main")
    assert "屏幕录制" in str(e.value)
    bad_tap = PcDriver(runner=make_runner([], fail_on="osascript"))
    with pytest.raises(DriverError) as e2:
        bad_tap.tap("pc-main", 10, 20, norm=False)
    assert "辅助功能" in str(e2.value)
    # repair 重新探测
    assert drv.repair() is True


def test_pc_driver_factory_env(tmp_path: Path, monkeypatch):
    from phonectl.config import Config
    from phonectl.devices.factory import default_drivers

    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path, token="x")
    monkeypatch.delenv("PHONECTL_PC_DRIVER", raising=False)
    monkeypatch.delenv("PHONECTL_WEB_CDP_URL", raising=False)
    assert not any(getattr(d, "platform", "") == "pc" for d in default_drivers(cfg))
    monkeypatch.setenv("PHONECTL_PC_DRIVER", "1")
    drvs = default_drivers(cfg)
    assert any(getattr(d, "platform", "") == "pc" for d in drvs)


@pytest.mark.skipif(sys.platform != "darwin", reason="仅 macOS 真实 JXA 探测")
def test_pc_driver_real_screen_size_macos():
    drv = PcDriver()
    w, h = drv.screen_size("pc-main")
    assert w > 0 and h > 0
    devs = drv.list_devices()
    assert devs[0].platform == "pc" and devs[0].meta["width"] == w and devs[0].meta["height"] == h
