from __future__ import annotations

import http.server
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from services.network.proxy_pool import ProxyPool, ProxyPoolError


class FakeResp:
    def __init__(self, status_code=200, data=None):
        self.status_code = status_code
        self._data = data if data is not None else {"origin": "203.0.113.9"}

    def json(self):
        return self._data


def test_pool_parse_select_sticky_failure_switch_and_fail_closed(monkeypatch):
    monkeypatch.delenv("PHONECTL_PROXIES", raising=False)
    with pytest.raises(ProxyPoolError):
        ProxyPool([])
    with pytest.raises(ProxyPoolError):
        ProxyPool(["ftp://bad:1"])
    p = ProxyPool(["http://a:1", "socks5://b:2", "http://a:1"], max_failures=2, cooldown_s=60)
    assert len(p.entries) == 2
    u1 = p.select("dev1")
    assert u1 in ("http://a:1", "socks5://b:2")
    # 粘性
    assert p.select("dev1") == u1
    # 另一个设备可复用同一健康代理（除非并发限制未实现）
    other = p.select("dev2")
    assert other in p.entries
    # 失败 1 次仍健康；失败 2 次不健康并切走 + 释放绑定
    p.report_failure(u1, error="timeout", device_id="dev1")
    assert p.entries[u1].healthy is True
    p.report_failure(u1, error="timeout", device_id="dev1")
    assert p.entries[u1].healthy is False and p.bound("dev1") is None
    u2 = p.select("dev1")
    assert u2 != u1 and u2 in p.entries
    assert p.last_switch["dev1"]["from"] == u1 and p.last_switch["dev1"]["to"] == u2
    # 把另一个也打挂 → fail-closed
    p.report_failure(u2, device_id="dev1")
    p.report_failure(u2, device_id="dev1")
    with pytest.raises(ProxyPoolError):
        p.select("dev1")
    # allow_unhealthy 可兜底返回
    p2 = ProxyPool(["http://a:1"], allow_unhealthy=True)
    p2.report_failure("http://a:1")
    p2.report_failure("http://a:1")
    assert p2.select("d") == "http://a:1"


def test_health_check_injected_and_real_local_proxy(monkeypatch):
    monkeypatch.delenv("PHONECTL_PROXIES", raising=False)
    p = ProxyPool(["http://10.0.0.1:8080", "socks5://10.0.0.2:1080"], check_url="http://check.local/ip", timeout=1)

    def fake_get(url, proxy, timeout):
        assert proxy == "http://10.0.0.1:8080" and url == "http://check.local/ip" and timeout == 1.0
        return FakeResp(200, {"origin": "198.51.100.7, 10.0.0.1"})

    ok = p.health_check("http://10.0.0.1:8080", http_get=fake_get)
    assert ok["ok"] is True and ok["exit_ip"] == "198.51.100.7" and ok["latency_ms"] >= 0
    assert p.entries["http://10.0.0.1:8080"].healthy is True
    # 失败标记
    bad = p.health_check("socks5://10.0.0.2:1080", http_get=lambda *a: (_ for _ in ()).throw(TimeoutError("boom")))
    assert bad["ok"] is False and "boom" in bad["error"]
    assert p.entries["socks5://10.0.0.2:1080"].healthy is False
    # 延迟最低者被优先选择（http 有延迟记录，socks 不健康）
    assert p.select("x") == "http://10.0.0.1:8080"

    # 真实 httpx 经本地 HTTP 代理请求（简单代理直接回 JSON，不走 CONNECT）
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({"origin": "192.0.2.55"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            return None

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        pool = ProxyPool([f"http://127.0.0.1:{port}"], check_url="http://check.local/ip", timeout=3)
        res = pool.health_check(f"http://127.0.0.1:{port}")
        assert res["ok"] is True and res["exit_ip"] == "192.0.2.55", res
        assert pool.select("dev-x") == f"http://127.0.0.1:{port}"
        assert pool.httpx_kwargs("dev-x")["proxy"].startswith("http://127.0.0.1:")
    finally:
        srv.shutdown()
        srv.server_close()


def test_cli_proxy_list_check_select(tmp_path: Path):
    repo = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PHONECTL_PROXIES": "http://p1:1,socks5://p2:2"}
    r = subprocess.run([sys.executable, "-m", "phonectl", "proxy", "list"],
                       cwd=str(repo), capture_output=True, text=True, timeout=30, env=env)
    assert r.returncode == 0, r.stderr
    assert "http://p1:1" in r.stdout and "socks5://p2:2" in r.stdout
    r2 = subprocess.run([sys.executable, "-m", "phonectl", "proxy", "select", "--device", "dev-x"],
                        cwd=str(repo), capture_output=True, text=True, timeout=30, env=env)
    assert r2.returncode == 0 and r2.stdout.strip() in ("http://p1:1", "socks5://p2:2")
    env_bad = {**os.environ, "PHONECTL_PROXIES": ""}
    r3 = subprocess.run([sys.executable, "-m", "phonectl", "proxy", "list"],
                        cwd=str(repo), capture_output=True, text=True, timeout=30, env=env_bad)
    assert r3.returncode != 0 and "未配置" in (r3.stderr + r3.stdout)
