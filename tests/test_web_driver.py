from __future__ import annotations

import http.server
import os
import socket
import subprocess
import threading
import time
from pathlib import Path

import httpx
import pytest

from phonectl.devices.drivers.web import WebCdpDriver

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"

PAGE1 = """<!doctype html><html><head><title>测试页一</title></head><body>
<h1>欢迎</h1>
<button id="b" aria-label="提交按钮" onclick="window.clicked=(window.clicked||0)+1;document.getElementById('out').textContent='clicked '+window.clicked">提交</button>
<input id="inp" aria-label="姓名" placeholder="请输入姓名">
<a href="/p2">下一页</a>
<div id="out">init</div>
</body></html>"""
PAGE2 = """<!doctype html><html><head><title>第二页</title></head><body><h1>page2 内容</h1></body></html>"""


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = (PAGE2 if self.path.startswith("/p2") else PAGE1).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        return None


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture(scope="module")
def web_env(tmp_path_factory):
    if not os.path.exists(CHROME):
        pytest.skip("未安装 Google Chrome")
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    web_port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    cdp_port = _free_port()
    profile = tmp_path_factory.mktemp("chrome-profile")
    proc = subprocess.Popen([
        CHROME, "--headless=new", f"--remote-debugging-port={cdp_port}",
        f"--user-data-dir={profile}", "--remote-allow-origins=*", "--no-first-run",
        "--no-default-browser-check", "--disable-gpu", "--disable-background-networking",
        "--disable-sync", "--window-size=800,600", "about:blank",
    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{cdp_port}"
    ok = False
    for _ in range(80):
        try:
            r = httpx.get(base + "/json/version", timeout=1.0)
            if r.status_code == 200:
                ok = True
                break
        except Exception:  # noqa: BLE001
            time.sleep(0.1)
    if not ok:
        proc.kill()
        srv.shutdown()
        srv.server_close()
        pytest.skip("headless Chrome CDP 启动失败")
    # 导航第一个页面 target 到测试页
    drv = WebCdpDriver(base, timeout=8)
    devs = []
    for _ in range(30):
        devs = drv.list_devices()
        if devs:
            break
        time.sleep(0.1)
    if not devs:
        proc.kill()
        srv.shutdown()
        srv.server_close()
        pytest.skip("Chrome 无 page target")
    did = devs[0].id
    drv.launch(did, f"http://127.0.0.1:{web_port}/")
    time.sleep(0.4)
    yield {"driver": drv, "base": base, "device_id": did, "web_port": web_port}
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
    srv.shutdown()
    srv.server_close()


def test_web_driver_real_cdp_observe_tap_type_screenshot_launch(web_env):
    drv: WebCdpDriver = web_env["driver"]
    did = web_env["device_id"]
    devs = drv.list_devices()
    assert any(d.id == did and d.platform == "web" for d in devs)
    w, h = drv.screen_size(did)
    assert w > 0 and h > 0
    obs = drv.observe(did)
    assert obs.width == w and obs.height == h
    assert "测试页一" in obs.screen_text and "欢迎" in obs.screen_text and "提交" in obs.screen_text
    labels = {n.get("label") for n in obs.nodes}
    assert "提交" in labels and "下一页" in labels
    btn = next(n for n in obs.nodes if n.get("label") == "提交")
    assert btn["type"] == "button" and len(btn["rect"]) == 4 and btn["rect"][2] > 0
    # 点按按钮中心（归一化坐标）→ onclick 生效
    bx, by, bw, bh = btn["rect"]
    drv.tap(did, (bx + bw / 2) / w, (by + bh / 2) / h, norm=True)
    time.sleep(0.25)
    obs2 = drv.observe(did)
    assert "clicked 1" in obs2.screen_text
    # 输入框：点击聚焦后输入文本
    inp = next(n for n in obs2.nodes if n["type"] == "input")
    ix, iy, iw, ih = inp["rect"]
    drv.tap(did, (ix + iw / 2) / w, (iy + ih / 2) / h, norm=True)
    drv.type_text(did, "张三")
    time.sleep(0.15)
    obs3 = drv.observe(did)
    inp3 = next(n for n in obs3.nodes if n["type"] == "input")
    assert inp3["value"] == "张三"
    # 滑动不报错
    drv.swipe(did, 0.5, 0.8, 0.5, 0.2, duration_ms=120, norm=True)
    # 截图 PNG / JPEG
    png = drv.screenshot(did)
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and len(png) > 500
    jpg = drv.screenshot_jpeg(did, 70)
    assert jpg[:2] == b"\xff\xd8" and len(jpg) > 500
    # 导航到第二页
    drv.launch(did, f"http://127.0.0.1:{web_env['web_port']}/p2")
    time.sleep(0.3)
    obs4 = drv.observe(did)
    assert "第二页" in obs4.screen_text and "page2" in obs4.screen_text
    # 按键：back 回到第一页
    drv.press(did, "back")
    time.sleep(0.3)
    assert "测试页一" in drv.observe(did).screen_text
    # 未设置 CDP / 未知设备
    d0 = WebCdpDriver("")
    assert d0.list_devices() == []
    with pytest.raises(Exception):
        d0.observe("web-nope")


def test_web_driver_factory_and_direct_device_errors(web_env, monkeypatch, tmp_path: Path):
    from phonectl.config import Config
    from phonectl.devices.factory import default_drivers

    monkeypatch.setenv("PHONECTL_WEB_CDP_URL", web_env["base"])
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path, token="x")
    drivers = default_drivers(cfg)
    web = [d for d in drivers if getattr(d, "platform", "") == "web"]
    assert len(web) == 1 and web[0].cdp_url == web_env["base"]
    assert any(d.platform == "web" and d.id == web_env["device_id"] for d in web[0].list_devices())
    monkeypatch.delenv("PHONECTL_WEB_CDP_URL", raising=False)
    assert not any(getattr(d, "platform", "") == "web" for d in default_drivers(cfg))
    # 未知按键报错
    with pytest.raises(Exception):
        web_env["driver"].press(web_env["device_id"], "f13")


def test_web_driver_with_flow_engine_text_locate(web_env, tmp_path: Path):
    from phonectl.config import Config
    from phonectl.flows.engine import FlowEngine
    from phonectl.flows.schema import parse_flow
    from phonectl.perceive.chain import PerceiveChain
    from phonectl.perceive.tree import TreePerceiver

    drv: WebCdpDriver = web_env["driver"]
    did = web_env["device_id"]
    drv.launch(did, f"http://127.0.0.1:{web_env['web_port']}/")
    time.sleep(0.4)
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path, token="x")
    cfg.ensure_dirs()
    flow = parse_flow({"name": "web-flow", "description": "web e2e", "steps": [
        "tap 提交",
        "tap 姓名",
        "type 李四",
        "expect clicked 1",
        "tap 下一页",
        "wait page2",
        "back",
        "wait 欢迎",
    ]})
    res = FlowEngine(drv, PerceiveChain([TreePerceiver()]), cfg).run(did, flow, {}, run_id="web-flow-test")
    assert res.ok is True, (res.error, [s for s in res.steps if not s.get("ok")])
    ops = [s.get("op") for s in res.steps]
    assert ops[0].startswith("tap") and "type" in " ".join(str(o) for o in ops)
    # 证据截图落盘（PNG，非空）
    shot_files = list((tmp_path / "runs" / "web-flow-test" / "shots").glob("*"))
    if shot_files:
        assert any(p.suffix == ".png" and p.stat().st_size > 500 for p in shot_files)


def test_web_driver_framepump_jpeg_stream_detects_page_change(web_env, tmp_path: Path):
    from phonectl.config import Config
    from phonectl.devices.pool import DevicePool
    from phonectl.perceive.chain import PerceiveChain
    from phonectl.perceive.tree import TreePerceiver
    from phonectl.service import AppState
    from phonectl.stream import get_pump

    drv: WebCdpDriver = web_env["driver"]
    did = web_env["device_id"]
    drv.launch(did, f"http://127.0.0.1:{web_env['web_port']}/")
    time.sleep(0.4)
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path, token="x")
    cfg.ensure_dirs()
    state = AppState(cfg, pool=DevicePool([drv]), chain=PerceiveChain([TreePerceiver()]))
    state.refresh_devices()
    devs = {d.id: d for d in state.pool.list_devices()}
    assert did in devs and devs[did].platform == "web"
    pump = get_pump(state, did, fps=8.0)
    pump.subscribe()
    try:
        first = pump.wait_next(-1, 5.0)
        assert first is not None, pump.error
        ver1, jpg1 = first
        assert jpg1[:2] == b"\xff\xd8" and len(jpg1) > 500
        # 点击按钮改变页面 → FramePump 抓到新版本 JPEG
        obs = drv.observe(did)
        w, h = obs.width, obs.height
        btn = next(n for n in obs.nodes if n.get("label") == "提交")
        bx, by, bw, bh = btn["rect"]
        drv.tap(did, (bx + bw / 2) / w, (by + bh / 2) / h, norm=True)
        second = pump.wait_next(ver1, 5.0)
        assert second is not None, pump.error
        ver2, jpg2 = second
        assert ver2 > ver1 and jpg2[:2] == b"\xff\xd8" and jpg2 != jpg1
        assert pump.frames >= 2 and pump.error is None
    finally:
        pump.unsubscribe()
        pump.close()
