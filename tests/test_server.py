from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from phonectl.config import Config
from phonectl.devices.pool import DevicePool
from phonectl.perceive.chain import PerceiveChain
from phonectl.perceive.tree import TreePerceiver
from phonectl.server.app import create_app, iter_events
from phonectl.service import AppState
from tests.conftest import FakeDriver

TOKEN = "test-token"


@pytest.fixture
def env(tmp_path):
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path)
    cfg.ensure_dirs()
    drv = FakeDriver()
    state = AppState(cfg, pool=DevicePool([drv]), chain=PerceiveChain([TreePerceiver()]))
    state.refresh_devices()
    (tmp_path / "flows.json").write_text(json.dumps({
        "demo": {"description": "示例", "steps": ["tap Menu", "observe"]},
    }, ensure_ascii=False))
    app = create_app(state, TOKEN)
    return {"client": TestClient(app), "state": state, "driver": drv,
            "flows": str(tmp_path / "flows.json"), "tmp": tmp_path, "token": TOKEN}


def H():
    return {"X-PhoneCtl-Token": TOKEN}


def test_health_public(env):
    r = env["client"].get("/health")
    assert r.status_code == 200 and r.json()["ok"] is True


def test_requires_token(env):
    c = env["client"]
    assert c.get("/devices").status_code == 401
    assert c.get("/devices", headers={"X-PhoneCtl-Token": "wrong"}).status_code == 401
    assert c.get("/devices", headers=H()).status_code == 200


def test_agent_entry_redirect_and_missing(env):
    c = env["client"]
    assert c.get("/agent/entry").status_code == 401
    r = c.get("/agent/entry", headers=H())
    assert r.status_code == 503 and "agent_web_not_running" in r.text
    chat = env["tmp"] / "chat"
    chat.mkdir(exist_ok=True)
    (chat / "agent-url.txt").write_text("http://127.0.0.1:8830/?token=abc123")
    r = c.get("/agent/entry?token=test-token", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "http://127.0.0.1:8830/?token=abc123"
    r2 = c.get("/agent/entry", headers=H(), follow_redirects=False)
    assert r2.status_code == 302


def test_index_has_agent_link(env):
    html = env["client"].get("/").text
    assert 'id="agentLink"' in html and "Agent 会话" in html


def test_devices_and_tap(env):
    c = env["client"]
    devs = c.get("/devices", headers=H()).json()
    assert devs[0]["id"] == "fake-1"
    r = c.post("/devices/fake-1/tap", headers=H(), json={"x": 0.5, "y": 0.25, "norm": True})
    assert r.status_code == 200
    x, y, norm = env["driver"].taps[-1]
    assert norm and x == 0.5 and y == 0.25


def test_observe_and_screenshot(env):
    c = env["client"]
    obs = c.get("/devices/fake-1/observe", headers=H()).json()
    assert obs["width"] == 402 and any("Add To Cart" in str(n) for n in obs["nodes"])
    shot = c.get("/devices/fake-1/screenshot", headers=H())
    assert shot.status_code == 200 and shot.headers["content-type"].startswith("image/png")
    assert shot.content.startswith(b"\x89PNG")


def test_flows_and_run_lifecycle(env):
    c = env["client"]
    flows = c.get("/flows", headers=H(), params={"flows": env["flows"]}).json()["flows"]
    assert flows[0]["name"] == "demo"
    r = c.post("/flows/demo/run", headers=H(), json={"device_id": "fake-1", "flows": env["flows"]})
    assert r.status_code == 200
    run_id = r.json()["run_id"]
    import time

    for _ in range(50):
        snap = c.get(f"/runs/{run_id}", headers=H()).json()
        if snap["state"] != "running":
            break
        time.sleep(0.05)
    assert snap["state"] == "done" and snap["result"]["ok"] is True
    rep = c.get(f"/runs/{run_id}/report.md", headers=H())
    assert rep.status_code == 200 and "demo" in rep.text
    assert c.get("/runs/unknown", headers=H()).status_code == 404


def test_run_unknown_flow_400(env):
    c = env["client"]
    r = c.post("/flows/nope/run", headers=H(), json={"device_id": "fake-1", "flows": env["flows"]})
    assert r.status_code == 400


def test_diff_endpoint(env):
    c = env["client"]
    ids = []
    import time

    for _ in range(2):
        r = c.post("/flows/demo/run", headers=H(), json={"device_id": "fake-1", "flows": env["flows"]})
        rid = r.json()["run_id"]
        ids.append(rid)
        for _ in range(50):
            if c.get(f"/runs/{rid}", headers=H()).json()["state"] != "running":
                break
            time.sleep(0.05)
    r = c.post("/runs/diff", headers=H(), json={"a": ids[0], "b": ids[1]})
    assert r.status_code == 200
    body = r.json()
    assert body["a"]["run_id"] == ids[0] and "markdown" in body


async def test_sse_event_iterator(env):
    state = env["state"]
    handle = state.start_run("demo", "fake-1", flows=env["flows"])
    events = [ev async for ev in iter_events(handle)]
    assert events[0]["type"] == "start"
    assert any(e["type"] == "step" for e in events)
    assert events[-1]["type"] == "done"


def test_web_index(env):
    r = env["client"].get("/")
    assert r.status_code == 200 and "PhoneCtl 设备墙 · 手机控制" in r.text


def test_group_run_endpoint(env):
    c = env["client"]
    r = c.post("/groups/shop-a/run", headers=H(), json={
        "device_ids": ["fake-1"], "flow": "demo", "flows": env["flows"], "jitter_ms": 0})
    assert r.status_code == 200
    body = r.json()
    assert body["group"] == "shop-a" and body["ok"] == 1 and body["failed"] == 0


def test_group_run_unknown_flow_400(env):
    c = env["client"]
    r = c.post("/groups/g/run", headers=H(), json={
        "device_ids": ["fake-1"], "flow": "nope", "flows": env["flows"], "jitter_ms": 0})
    assert r.status_code == 400


def test_group_action_tap_and_validation(env):
    c = env["client"]
    r = c.post("/groups/g/actions", headers=H(), json={
        "device_ids": ["fake-1"], "action": "tap", "params": {"x": 0.4, "y": 0.6}, "jitter_ms": 0})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] == 1 and body["failed"] == 0 and body["group"] == "g"
    assert env["driver"].taps[-1][:2] == (0.4, 0.6)
    r2 = c.post("/groups/g/actions", headers=H(), json={
        "device_ids": ["fake-1"], "action": "explode", "params": {}, "jitter_ms": 0})
    assert r2.status_code == 400


def test_stream_endpoint_mjpeg_and_auth(env):
    c = env["client"]
    assert c.get("/devices/fake-1/stream").status_code == 401
    assert c.get("/devices/nope/stream", headers=H()).status_code == 404
    from phonectl.stream import close_all

    try:
        with c.stream("GET", "/devices/fake-1/stream", headers=H()) as r:
            assert r.status_code == 200
            assert r.headers["content-type"].startswith("multipart/x-mixed-replace")
            data = b""
            for chunk in r.iter_raw():
                data += chunk
                if data.count(b"--frame") >= 2 or len(data) > 200000:
                    break
            assert b"--frame" in data and b"\xff\xd8" in data
    finally:
        close_all(env["state"])


def test_driver_error_maps_to_503(tmp_path):
    from phonectl.devices.drivers.base import DriverError
    from phonectl.models import Device, Observation

    class BrokenDriver(FakeDriver):
        def observe(self, device_id):
            raise DriverError("WDA 未就绪（测试）")

        def screenshot(self, device_id):
            raise DriverError("WDA 未就绪（测试）")

    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path)
    cfg.ensure_dirs()
    drv = BrokenDriver()
    state = AppState(cfg, pool=DevicePool([drv]), chain=PerceiveChain([TreePerceiver()]))
    state.refresh_devices()
    c = TestClient(create_app(state, TOKEN), raise_server_exceptions=False)
    r = c.get("/devices/fake-1/observe", headers=H())
    assert r.status_code == 503
    assert "WDA 未就绪" in r.json()["detail"]
    r2 = c.get("/devices/fake-1/screenshot", headers=H())
    assert r2.status_code == 503


def test_record_roundtrip(env):
    c = env["client"]
    assert c.post("/record/start", headers=H()).json()["recording"] is True
    r = c.post("/devices/fake-1/tap-text", headers=H(), json={"target": "Menu"})
    assert r.status_code == 200 and r.json()["source"] == "tree"
    assert c.post("/devices/fake-1/tap", headers=H(), json={"x": 0.5, "y": 0.25, "norm": True}).status_code == 200
    assert c.post("/devices/fake-1/type", headers=H(), json={"text": "hi"}).status_code == 200
    assert c.get("/devices/fake-1/observe", headers=H()).status_code == 200
    status = c.get("/record/status", headers=H()).json()
    assert status["recording"] is True and len(status["steps"]) == 4
    stop = c.post("/record/stop", headers=H(), json={"name": "rec1"})
    assert stop.status_code == 200
    flow = stop.json()["flow"]
    assert flow["steps"][0] == {"op": "tap Menu"}
    assert flow["steps"][1]["op"].startswith("tapxy 201 ")
    assert flow["steps"][2] == {"op": "type hi"} and flow["steps"][3] == {"op": "observe"}
    saved = stop.json()["path"]
    from pathlib import Path

    assert Path(saved).exists() and "rec1" in Path(saved).read_text()
    assert c.get("/record/status", headers=H()).json()["recording"] is False
    # 录制出来的流程可直接跑
    run = c.post("/flows/rec1/run", headers=H(), json={"device_id": "fake-1", "flows": saved})
    assert run.status_code == 200
    r_submit = c.post("/devices/fake-1/type", headers=H(), json={"text": "13800138000", "submit": True})
    assert r_submit.status_code == 200 and r_submit.json().get("submit") is True


def test_press_button_home_back(env):
    c, drv = env["client"], env["driver"]
    r = c.post("/devices/fake-1/press", headers=H(), json={"button": "home"})
    assert r.status_code == 200 and r.json() == {"ok": True, "button": "home"}
    r = c.post("/devices/fake-1/press", headers=H(), json={"button": "back"})
    assert r.status_code == 200 and r.json()["button"] == "back"
    assert drv.pressed == ["home", "back"]
    # 白名单校验：其它键 422；无 token 401
    assert c.post("/devices/fake-1/press", headers=H(), json={"button": "volume_up"}).status_code == 422
    assert c.post("/devices/fake-1/press", json={"button": "home"}).status_code == 401
    # 录制时 back 会落成 flow 步骤
    assert c.post("/record/start", headers=H()).json()["recording"] is True
    assert c.post("/devices/fake-1/press", headers=H(), json={"button": "back"}).status_code == 200
    steps = c.get("/record/status", headers=H()).json()["steps"]
    assert steps and steps[-1] == {"op": "back"}
    c.post("/record/stop", headers=H(), json={"name": "press-rec"})


def test_flow_get_validate_save(env):
    c = env["client"]
    flows = env["flows"]
    got = c.get("/flows/demo", headers=H(), params={"flows": flows})
    assert got.status_code == 200 and got.json()["flow"]["steps"][0] == "tap Menu"
    assert c.get("/flows/nope", headers=H(), params={"flows": flows}).status_code == 404

    ok = c.post("/flows/validate", headers=H(), json={"flow": {"steps": ["tap Menu", "observe"]}})
    assert ok.status_code == 200 and ok.json()["steps"] == 2
    bad = c.post("/flows/validate", headers=H(), json={"flow": {"steps": ["explode"]}})
    assert bad.status_code == 400

    saved = c.post("/flows/save", headers=H(), json={
        "name": "edited", "flow": {"description": "x", "steps": ["tap Menu", "sleep 1"]}, "flows": flows})
    assert saved.status_code == 200
    again = c.get("/flows/edited", headers=H(), params={"flows": flows}).json()
    assert again["flow"]["steps"] == ["tap Menu", "sleep 1"]
    # 保存前必须通过校验
    bad_save = c.post("/flows/save", headers=H(), json={
        "name": "broken", "flow": {"steps": ["explode"]}, "flows": flows})
    assert bad_save.status_code == 400


def test_record_stop_empty_is_400(env):
    c = env["client"]
    c.post("/record/start", headers=H())
    r = c.post("/record/stop", headers=H(), json={"name": "empty-rec"})
    assert r.status_code == 400 and "没有录到" in r.json()["detail"]


def test_api_chat_sse(env):
    from phonectl.server.app import create_app
    from tests.test_agent import FakeLlm, call

    llm = FakeLlm([
        {"role": "assistant", "content": "", "tool_calls": [call("tap_text", {"target": "Menu"})]},
        {"role": "assistant", "content": "已点开 Menu"},
    ])
    c = TestClient(create_app(env["state"], TOKEN, llm=llm))
    with c.stream("POST", "/api/chat", headers=H(),
                  json={"goal": "点开 Menu", "device_id": "fake-1"}) as r:
        assert r.status_code == 200
        text = "".join(r.iter_text())
    assert '"type": "tool"' in text and "已点开 Menu" in text and '"type": "done"' in text
    assert '"ok": true' in text
    # 空目标 422
    assert c.post("/api/chat", headers=H(), json={"goal": ""}).status_code == 422
    # 未知设备 404（KeyError 处理器）
    r = c.post("/api/chat", headers=H(), json={"goal": "x", "device_id": "nope"})
    assert r.status_code in (404, 400)


def test_swipe_endpoint_and_record(env):
    c = env["client"]
    r = c.post("/devices/fake-1/swipe", headers=H(),
               json={"x1": 0.5, "y1": 0.8, "x2": 0.5, "y2": 0.2})
    assert r.status_code == 200
    assert env["driver"].swipes[-1][5] is True
    c.post("/record/start", headers=H())
    c.post("/devices/fake-1/swipe", headers=H(), json={"x1": 0.8, "y1": 0.5, "x2": 0.2, "y2": 0.5})
    c.post("/devices/fake-1/swipe", headers=H(), json={"x1": 0.5, "y1": 0.2, "x2": 0.5, "y2": 0.8})
    steps = c.get("/record/status", headers=H()).json()["steps"]
    assert steps[-2] == {"op": "swipe left"} and steps[-1] == {"op": "swipe down"}


def test_device_repair_endpoint(env):
    c = env["client"]
    assert c.post("/devices/nope/repair", headers=H()).status_code == 404
    # FakeDriver 无 repair() → 400 可读错误，不是 500
    r = c.post("/devices/fake-1/repair", headers=H())
    assert r.status_code == 400 and "repair" in r.json()["detail"]
    assert c.post("/devices/fake-1/repair").status_code == 401


def test_cli_repair_rebuild_parses():
    from phonectl.cli import build_parser

    args = build_parser().parse_args(["repair", "--rebuild"])
    assert args.rebuild is True and args.func.__name__ == "cmd_repair"


def test_stream_503_when_no_first_frame(tmp_path):
    from phonectl.devices.drivers.base import DriverError

    class BrokenShot(FakeDriver):
        def screenshot(self, device_id):
            raise DriverError("iPhone 已锁屏（流测试）")

    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path)
    cfg.ensure_dirs()
    drv = BrokenShot()
    state = AppState(cfg, pool=DevicePool([drv]), chain=PerceiveChain([TreePerceiver()]))
    state.refresh_devices()
    c = TestClient(create_app(state, TOKEN), raise_server_exceptions=False)
    r = c.get("/devices/fake-1/stream", headers=H())
    assert r.status_code == 503 and "锁屏" in r.json()["detail"]
    from phonectl.stream import close_all

    close_all(state)


def test_screenshot_content_type_matches_magic(env):
    env["driver"].screenshot = lambda device_id: b"\xff\xd8\xff\xe0" + b"0" * 32
    r = env["client"].get("/devices/fake-1/screenshot", headers=H())
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/jpeg")
    env["driver"].screenshot = lambda device_id: b"not-an-image"
    r2 = env["client"].get("/devices/fake-1/screenshot", headers=H())
    assert r2.status_code == 200 and r2.headers["content-type"].startswith("application/octet-stream")


def test_web_assets_disable_heuristic_cache(env):
    """设备墙前端热改：HTML 不能缓存（no-store），静态资源必须每次回源校验（no-cache）。"""
    c = env["client"]
    r = c.get("/")
    assert r.status_code == 200
    assert "no-store" in r.headers.get("cache-control", "")
    r2 = c.get("/web/css/tokens.css")
    assert r2.status_code == 200
    assert "no-cache" in r2.headers.get("cache-control", "")


def test_web_rev_endpoint(env):
    """前端资源版本号：公开接口，16 位十六进制；文件未变时稳定，改动后变化。"""
    import os, time
    c = env["client"]
    r = c.get("/web/rev")
    assert r.status_code == 200
    rev = r.json()["rev"]
    assert len(rev) == 16 and all(ch in "0123456789abcdef" for ch in rev)
    assert c.get("/web/rev").json()["rev"] == rev
    from pathlib import Path
    web_dir = Path(__file__).resolve().parents[1] / "web"
    idx = web_dir / "index.html"
    st = idx.stat()
    try:
        os.utime(idx, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
        assert c.get("/web/rev").json()["rev"] != rev
    finally:
        os.utime(idx, ns=(st.st_atime_ns, st.st_mtime_ns))
    time.sleep(0.01)


def test_web_index_and_modules_carry_rev(env):
    """HTML 里的 ?v= 与 JS 相对 import 都带当前 rev：避免新 HTML 配旧 CSS/JS（缓存残留）。"""
    c = env["client"]
    rev = c.get("/web/rev").json()["rev"]
    html = c.get("/").text
    assert f"/web/css/tokens.css?v={rev}" in html
    assert f"/web/js/main.js?v={rev}" in html
    js = c.get("/web/js/main.js")
    assert js.status_code == 200 and "javascript" in js.headers.get("content-type", "")
    assert f"'./api.js?v={rev}'" in js.text
    assert "no-cache" in js.headers.get("cache-control", "")
    css = c.get("/web/css/tokens.css")
    assert "no-cache" in css.headers.get("cache-control", "")
