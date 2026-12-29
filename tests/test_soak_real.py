from __future__ import annotations

import importlib.util
import io
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("soak_real", ROOT / "tools" / "soak-real.py")
assert _spec and _spec.loader
soak_real = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(soak_real)


def _png() -> bytes:
    b = io.BytesIO()
    Image.new("RGB", (16, 16), (10, 20, 30)).save(b, format="PNG")
    return b.getvalue()


class _Server:
    def __init__(self, fail_shot: bool = False, jpeg_shot: bool = False, action_ok: bool = True):
        self.fail_shot = fail_shot
        self.jpeg_shot = jpeg_shot
        self.action_ok = action_ok
        self.requests: list[str] = []
        self.action_requests: list[str] = []
        self.httpd: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None

    def start(self) -> str:
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                _ = self.rfile.read(length)
                outer.requests.append(self.path)
                if self.path.startswith("/flows/") and self.path.endswith("/run"):
                    outer.action_requests.append(self.path)
                    body = json.dumps({"run_id": "act-1", "state": "running"}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()

            def do_GET(self):
                outer.requests.append(self.path)
                if self.path == "/devices":
                    body = json.dumps([{"id": "dev1", "state": "ready", "platform": "android"}]).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif self.path.endswith("/screenshot"):
                    if outer.fail_shot:
                        self.send_response(500)
                        self.send_header("Content-Length", "4")
                        self.end_headers()
                        self.wfile.write(b"boom")
                    else:
                        data = b"\xff\xd8\xff\xe0" + b"0" * 32 if outer.jpeg_shot else _png()
                        self.send_response(200)
                        self.send_header("Content-Type", "image/png")
                        self.send_header("Content-Length", str(len(data)))
                        self.end_headers()
                        self.wfile.write(data)
                elif self.path.endswith("/observe"):
                    body = json.dumps({"device_id": "dev1", "screen_text": "ok", "nodes": []}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif self.path.endswith("/stream"):
                    self.send_response(200)
                    self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                    self.end_headers()
                    jpg = b"\xff\xd8\xff\xe0" + b"x" * 16
                    for _ in range(2):
                        chunk = (b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: " + str(len(jpg)).encode()
                                 + b"\r\n\r\n" + jpg + b"\r\n")
                        self.wfile.write(chunk)
                        self.wfile.flush()
                elif self.path.startswith("/runs/"):
                    body = json.dumps({"run_id": "act-1", "state": "done",
                                       "result": {"ok": outer.action_ok}}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()

            def log_message(self, *a):
                return None

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        return f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def stop(self):
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()


def test_soak_real_mock_success_and_reports(tmp_path: Path):
    srv = _Server()
    base = srv.start()
    try:
        rep = soak_real.run_real_soak(base_url=base, token="t", iterations=1, stream_seconds=0.5,
                                      out=tmp_path / "soak-real")
        assert rep["passed"] is True and rep["mode"] == "real"
        assert rep["total"] == 1 and rep["ok"] == 1 and rep["failed"] == 0
        d = rep["per_device"]["dev1"]
        assert d["ok"] == 1 and d["shot_p95_ms"] >= 0 and d["obs_p95_ms"] >= 0
        assert d["stream_samples"] == 1 and d["stream_fail"] == 0 and d["stream_frames"] >= 1
        assert d["stream_first_p95_ms"] is not None and d["stream_first_p95_ms"] < 1000
        assert any(p.endswith("/screenshot") for p in srv.requests)
        assert any(p.endswith("/observe") for p in srv.requests)
        assert any(p.endswith("/stream") for p in srv.requests)
        j = json.loads((tmp_path / "soak-real" / "report.json").read_text(encoding="utf-8"))
        assert j["passed"] is True and "dev1" in j["per_device"]
        md = (tmp_path / "soak-real" / "report.md").read_text(encoding="utf-8")
        assert "soak-real" in md and "通过" in md and "dev1" in md
        # 任务分布：2 设备 × iterations
        srv.requests.clear()
        rep2 = soak_real.run_real_soak(base_url=base, token="t", devices=["dev1"], iterations=2,
                                       stream_seconds=0)
        assert rep2["total"] == 2 and rep2["per_device"]["dev1"]["stream_samples"] == 0
    finally:
        srv.stop()


def test_soak_real_failure_and_jpeg_screenshot_accepted():
    srv = _Server(fail_shot=True)
    base = srv.start()
    try:
        rep = soak_real.run_real_soak(base_url=base, token="t", devices=["dev1"], iterations=1,
                                      stream_seconds=0)
        assert rep["passed"] is False and rep["failed"] == 1 and rep["fail_rate"] == 1.0
        assert any("fail_rate" in v for v in rep["violations"])
        errs = " ".join(e["error"] for e in rep["errors"])
        assert "screenshot http_500" in errs
        assert "bad_image" not in errs
    finally:
        srv.stop()
    srv2 = _Server(jpeg_shot=True)
    base2 = srv2.start()
    try:
        rep2 = soak_real.run_real_soak(base_url=base2, token="t", devices=["dev1"], iterations=1,
                                       stream_seconds=0)
        assert rep2["passed"] is True, rep2["errors"]
    finally:
        srv2.stop()


def test_soak_real_interactive_actions(tmp_path: Path):
    from phonectl.flows.schema import load_flows_file

    flows = load_flows_file(ROOT / "profiles" / "soak-interactive.json")
    assert {"soak-android", "soak-ios"} <= set(flows)
    srv = _Server(action_ok=True)
    base = srv.start()
    try:
        rep = soak_real.run_real_soak(base_url=base, token="t", devices=["dev1"], iterations=1,
                                      stream_seconds=0.4, interactive=True, action_interval=0.5,
                                      action_timeout=5, out=tmp_path / "soak-act")
        assert rep["mode"] == "real-interactive" and rep["passed"] is True, rep["errors"]
        inter = rep["interactive"]
        assert inter["enabled"] is True and inter["devices"] == {"dev1": "soak-android"}
        assert inter["total"] >= 1 and inter["failed"] == 0
        d = rep["per_device"]["dev1"]
        assert d["action_flow"] == "soak-android" and d["action_total"] >= 1 and d["action_ok"] >= 1
        assert any(p == "/flows/soak-android/run" for p in srv.action_requests)
        md = (tmp_path / "soak-act" / "report.md").read_text(encoding="utf-8")
        assert "交互动作" in md and "soak-android" in md and "✅ 通过" in md
    finally:
        srv.stop()

    # 动作失败计入 violation 并让 soak 未达标
    srv2 = _Server(action_ok=False)
    base2 = srv2.start()
    try:
        rep2 = soak_real.run_real_soak(base_url=base2, token="t", devices=["dev1"], iterations=1,
                                       stream_seconds=0.4, interactive=True, action_interval=0.5,
                                       action_timeout=5)
        assert rep2["interactive"]["failed"] >= 1
        assert rep2["passed"] is False
        assert any("action_fail_rate" in v for v in rep2["violations"])
    finally:
        srv2.stop()

    # 缺少流程文件 / 平台未匹配：提前报错
    try:
        soak_real.run_real_soak(base_url="http://127.0.0.1:9", token="t", devices=["dev1"],
                                iterations=1, stream_seconds=0, interactive=True,
                                flows_file="/nonexistent-flows.json")
    except FileNotFoundError:
        pass
    else:  # pragma: no cover
        raise AssertionError("缺流程文件应报错")
