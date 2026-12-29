"""内置 iPhone CoreDevice（pymobiledevice3 代理）与内置视觉服务、Web CDP 过滤的单元测试。"""
from __future__ import annotations

import base64
import json
import sys
from pathlib import Path

import pytest

pytest.importorskip("pymobiledevice3")

from phonectl import embedded_vision, pmd3
from phonectl.config import Config
from phonectl.devices.drivers.web import is_own_ui_url


# ---------------------------------------------------------------- pmd3
def test_pmd3_cmd_dev_and_frozen(monkeypatch):
    monkeypatch.delenv("PHONECTL_PYMOBILEDEVICE3", raising=False)
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert pmd3.cmd(["developer", "core-device", "get-device-info"]) == [
        sys.executable, "-m", "pymobiledevice3", "developer", "core-device", "get-device-info"]
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert pmd3.cmd(["list"]) == [sys.executable, "pmd3", "--", "list"]
    monkeypatch.setenv("PHONECTL_PYMOBILEDEVICE3", "/opt/custom/pmd3")
    assert pmd3.cmd(["list"]) == ["/opt/custom/pmd3", "list"]


def test_pmd3_available_and_version():
    assert pmd3.available() is True
    assert pmd3.version() and pmd3.version()[0].isdigit()


def test_pmd3_is_bundled_false_in_source(monkeypatch):
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    assert pmd3.is_bundled() is False


def test_pmd3_cli_proxy_runs_pymobiledevice3(monkeypatch, capsys):
    """`phonectl pmd3 -- -h` 应把参数透传给 pymobiledevice3 并返回 0。"""
    from phonectl.cli import main

    rc = main(["pmd3", "--", "-h"])
    out = capsys.readouterr().out
    assert rc == 0 and ("pymobiledevice3" in out or "Usage" in out)


def test_run_py_executes_script_with_argv_and_syspath(tmp_path: Path, capsys):
    lib = tmp_path / "helper_mod.py"
    lib.write_text("VALUE = 41\n", encoding="utf-8")
    script = tmp_path / "s.py"
    script.write_text("import sys, helper_mod\nprint('args', sys.argv[1:])\nprint('val', helper_mod.VALUE + 1)\nsys.exit(3)\n", encoding="utf-8")
    from phonectl.cli import main

    rc = main(["run-py", str(script), "--", "--foo", "bar"])
    out = capsys.readouterr().out
    assert rc == 3 and "args ['--foo', 'bar']" in out and "val 42" in out


def test_coredevice_call_sites_use_pmd3(monkeypatch):
    """capture_coredevice / coredevice_hid 的 `_run` 必须走 pmd3.cmd（冻结态不能再 `-m`）。"""
    from phonectl.devices.capture_coredevice import CoreDeviceCapture
    from phonectl.devices.coredevice_hid import _DefaultPymobileBackend

    captured: list[list[str]] = []

    def fake_run(cmd, **kw):
        captured.append(list(cmd))

        class R:
            returncode = 0
            stdout = "ok"
            stderr = ""

        return R()

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr("phonectl.devices.coredevice_hid.subprocess.run", fake_run)
    be = _DefaultPymobileBackend("00008110-TEST")
    be._run(["developer", "core-device", "universal-hid-service", "status"], timeout=5)
    assert captured and captured[0][:3] == [sys.executable, "pmd3", "--"]

    captured.clear()
    monkeypatch.setattr("phonectl.devices.capture_coredevice.subprocess.run", fake_run)
    cap = CoreDeviceCapture(udid="00008110-TEST")
    cap._run(["developer", "core-device", "screen-capture", "screenshot", "/tmp/x.png"], 10)
    assert captured and captured[0][:3] == [sys.executable, "pmd3", "--"]


# ---------------------------------------------------------------- embedded vision
def test_should_embed_matrix(monkeypatch, tmp_path):
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path)
    monkeypatch.delenv("PHONECTL_VISION_URL", raising=False)
    monkeypatch.delenv("PHONECTL_EMBED_VISION", raising=False)
    monkeypatch.delattr(sys, "frozen", raising=False)
    ok, reason = embedded_vision.should_embed(cfg)
    assert ok is False and "源码模式" in reason

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    ok2, reason2 = embedded_vision.should_embed(cfg)
    assert ok2 is True and "打包运行时" in reason2

    monkeypatch.setenv("PHONECTL_EMBED_VISION", "0")
    assert embedded_vision.should_embed(cfg)[0] is False

    monkeypatch.setenv("PHONECTL_EMBED_VISION", "1")
    monkeypatch.setenv("PHONECTL_VISION_URL", "http://127.0.0.1:9999")
    cfg.vision_url = "http://127.0.0.1:9999"
    assert embedded_vision.should_embed(cfg)[0] is False


def test_maybe_start_embedded_sets_cfg_and_env(tmp_path, monkeypatch):
    import os
    import socket
    import types

    # 绑一个真监听的 socket 顶替内置视觉端口，maybe_start 的等待立刻就绪（不然空转 8s）
    lsock = socket.socket()
    lsock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    lsock.bind(("127.0.0.1", 0))
    lsock.listen(8)
    port = lsock.getsockname()[1]

    monkeypatch.setenv("PHONECTL_EMBED_VISION", "1")
    monkeypatch.setenv("PHONECTL_VISION_PORT", str(port))
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    os.environ.pop("PHONECTL_VISION_URL", None)
    os.environ.pop("PHONECTL_YOLO_MODEL", None)
    embedded_vision.reset_for_tests()
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path)
    cfg.vision_url = ""
    started: list[tuple] = []

    class FakeServer:
        def __init__(self, config):
            self.config = config

        def run(self):
            started.append((self.config.host, self.config.port))

    class FakeConfig:
        def __init__(self, app, host, port, log_level="warning", access_log=False):
            assert app is not None
            self.host, self.port = host, port

    fake_mod = types.ModuleType("uvicorn")
    fake_mod.Server = FakeServer
    fake_mod.Config = FakeConfig
    monkeypatch.setitem(sys.modules, "uvicorn", fake_mod)
    try:
        res = embedded_vision.maybe_start(cfg)
        assert res["started"] is True and res["url"] == f"http://127.0.0.1:{port}"
        assert cfg.vision_url == f"http://127.0.0.1:{port}"
        assert os.environ["PHONECTL_VISION_URL"] == f"http://127.0.0.1:{port}"
        # 幂等：第二次直接返回已启动
        res2 = embedded_vision.maybe_start(cfg)
        assert res2["started"] is True and res2["reason"] == "已启动"
    finally:
        # 注意：maybe_start 直接改了 os.environ，必须直接 pop（monkeypatch.delenv 会把泄露值记进 undo 再恢复）
        os.environ.pop("PHONECTL_VISION_URL", None)
        os.environ.pop("PHONECTL_YOLO_MODEL", None)
        embedded_vision.reset_for_tests()
        lsock.close()


def test_bundled_model_path_finds_meipass(monkeypatch, tmp_path):
    mp = tmp_path / "me"
    (mp / "assets" / "bin" / "models").mkdir(parents=True)
    (mp / "assets" / "bin" / "models" / "yolox_tiny.onnx").write_bytes(b"x")
    monkeypatch.setattr(sys, "_MEIPASS", str(mp), raising=False)
    assert embedded_vision.bundled_model_path() == str(mp / "assets" / "bin" / "models" / "yolox_tiny.onnx")
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    assert embedded_vision.bundled_model_path() == ""


# ---------------------------------------------------------------- web CDP 过滤
def test_own_ui_url_filter():
    assert is_own_ui_url("http://127.0.0.1:8840/?token=abc") is True
    assert is_own_ui_url("http://localhost:8840/") is True
    assert is_own_ui_url("devtools://devtools/bundled/inspector.html") is True
    assert is_own_ui_url("chrome://settings") is True
    assert is_own_ui_url("https://example.com/") is False
    assert is_own_ui_url("about:blank") is False
    assert is_own_ui_url("http://127.0.0.1:18840/", http_port="18840") is True
    assert is_own_ui_url("http://127.0.0.1:9222/json", http_port="18840") is False
    # Agent 会话窗口（8830 / PHONECTL_AGENT_PORT）也不能算 web 设备
    assert is_own_ui_url("http://127.0.0.1:8830/?token=abc", http_port="18840", agent_port="8830") is True
    assert is_own_ui_url("http://localhost:8830/", http_port="18840", agent_port="8830") is True
    assert is_own_ui_url("http://127.0.0.1:8831/", http_port="18840", agent_port="8830") is False


def test_web_driver_list_devices_filters_own_wall(monkeypatch):
    from phonectl.devices.drivers.web import WebCdpDriver

    d = WebCdpDriver("http://127.0.0.1:9333")
    monkeypatch.setattr(d, "_targets", lambda: [
        {"id": "A", "title": "PhoneCtl 设备墙", "url": "http://127.0.0.1:8840/?token=x"},
        {"id": "B", "title": "about:blank", "url": "about:blank"},
        {"id": "C", "title": "Example", "url": "https://example.com/"},
    ])
    ids = [x.id for x in d.list_devices()]
    assert ids == ["web-B", "web-C"]


# ---------------------------------------------------------------- config 冻结态默认路径
def test_frozen_config_avoids_desktop_paths(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / "me"), raising=False)
    monkeypatch.delenv("IPHONE_USE_DIR", raising=False)
    monkeypatch.delenv("PHONECTL_APP_REPO", raising=False)
    monkeypatch.chdir("/")
    cfg = Config(data_root=tmp_path / "data")
    assert "Desktop" not in str(cfg.iphone_use_dir)
    assert "Desktop" not in str(cfg.app_repo)


def test_frozen_config_prefers_bundled_iphone_use(tmp_path, monkeypatch):
    me = tmp_path / "me"
    (me / "iphone-use" / "server").mkdir(parents=True)
    (me / "iphone-use" / "server" / "iphone_use.py").write_text("# stub\n", encoding="utf-8")
    monkeypatch.setattr(sys, "_MEIPASS", str(me), raising=False)
    monkeypatch.delenv("IPHONE_USE_DIR", raising=False)
    monkeypatch.chdir("/")
    cfg = Config(data_root=tmp_path / "data")
    assert cfg.iphone_use_dir == me / "iphone-use"


def test_source_config_keeps_desktop_default(tmp_path, monkeypatch):
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    monkeypatch.delenv("IPHONE_USE_DIR", raising=False)
    monkeypatch.delenv("PHONECTL_APP_REPO", raising=False)
    cfg = Config(data_root=tmp_path / "data")
    assert str(cfg.iphone_use_dir).endswith("iPhone-use")
    assert cfg.app_repo == ""


def test_cli_py_shim_runs_script_like_run_py(tmp_path):
    """冻结态：`phonectl <script.py> [args]` 必须等价 `phonectl run-py <script.py> [args]`。

    iPhone-use 的 wda_setup.py 用 `sys.executable` 起 worker 子进程；冻结后 sys.executable 是 phonectl，
    没有这个兼容分支就会 `argument cmd: invalid choice: .../wda_setup.py`，WDA 永不启动。
    """
    script = tmp_path / "child.py"
    script.write_text("import sys\nprint('child args', sys.argv[1:])\nsys.exit(7)\n", encoding="utf-8")
    from phonectl.cli import main

    rc = main([str(script), "--worker", "STATE", "jobid", "tok"])
    out = capsys_out = None
    import io
    from contextlib import redirect_stdout
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc2 = main([str(script), "--worker", "STATE", "jobid", "tok"])
    out = buf.getvalue()
    assert rc == 7 and rc2 == 7
    assert "--worker" in out and "jobid" in out and "surviving" not in out


def test_coredevice_driver_uses_pmd3_in_frozen(monkeypatch):
    """CoreDeviceDriver 的 usbmux 枚举与 launch 必须走 pmd3.cmd（冻结态不能 `-m pymobiledevice3`）。"""
    import types
    from phonectl.devices.drivers import coredevice as cd

    calls: list[list[str]] = []

    def fake_run(cmd, **kw):
        calls.append(list(cmd))
        return types.SimpleNamespace(returncode=0, stdout="[]", stderr="")

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(cd.subprocess, "run", fake_run)
    assert cd._usbmux_iphone_devices() == []
    assert calls[-1][1:4] == ["pmd3", "--", "usbmux"] and calls[-1][4] == "list"

    d = cd.CoreDeviceDriver(lister=lambda: [], transport_factory=lambda u: None,
                            capture_factory=lambda u: None)
    d.launch("UDID-X", "com.apple.Preferences")
    assert calls[-1][1:4] == ["pmd3", "--", "developer"]
    assert calls[-1][-2:] == ["launch-application", "com.apple.Preferences"]
