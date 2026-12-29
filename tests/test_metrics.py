"""tests/test_metrics.py — Prometheus 文本格式指标（/metrics）。"""
from __future__ import annotations

import threading
from pathlib import Path

from fastapi.testclient import TestClient

from phonectl.config import Config
from phonectl.devices.pool import DevicePool
from phonectl.metrics import CONTENT_TYPE, Metrics
from phonectl.perceive.chain import PerceiveChain
from phonectl.perceive.tree import TreePerceiver
from phonectl.server.app import create_app as create_control_app
from phonectl.service import AppState
from services.audit.app import create_app as create_audit_app
from services.billing.app import create_app as create_billing_app
from services.cloud.app import create_app as create_cloud_app
from services.cloud.tenant_store import TenantStore
from services.licensing.app import create_app as create_licensing_app
from services.market.app import create_app as create_market_app
from services.vision.app import create_app as create_vision_app
from tests.conftest import FakeDriver


def test_metrics_render_format_labels_escaping_and_types():
    m = Metrics("control", "1.2.3", started_at=0.0)
    m.inc("phonectl_http_requests_total", 2, labels={"method": "GET", "path": "/health", "status": "200"},
          help="Total HTTP requests")
    m.inc("phonectl_http_requests_total", 1, labels={"method": "POST", "path": "/devices/{device_id}/tap", "status": "401"})
    m.inc("phonectl_http_requests_total", 1, labels={"method": "GET", "path": 'weird "quoted"\\path\nx', "status": "200"})
    m.observe("phonectl_http_request_duration_seconds", 0.25, labels={"method": "GET", "path": "/health"})
    m.observe("phonectl_http_request_duration_seconds", 0.75, labels={"method": "GET", "path": "/health"})
    m.set("phonectl_custom_gauge", 42, labels={"k": "v"}, help="Custom gauge")
    out = m.render()
    assert out.endswith("\n")
    lines = out.splitlines()
    # info / uptime / service_info
    assert 'phonectl_info{service="control",version="1.2.3"} 1' in lines
    assert 'phonectl_service_info{service="control",version="1.2.3"} 1' in lines
    assert any(ln.startswith("phonectl_uptime_seconds ") for ln in lines)
    # counter
    assert "# TYPE phonectl_http_requests_total counter" in lines
    assert 'phonectl_http_requests_total{method="GET",path="/health",status="200"} 2' in lines
    assert 'phonectl_http_requests_total{method="POST",path="/devices/{device_id}/tap",status="401"} 1' in lines
    # 标签转义：引号/反斜杠/换行
    assert 'path="weird \\"quoted\\"\\\\path\\nx"' in out
    # summary sum/count
    assert "# TYPE phonectl_http_request_duration_seconds summary" in lines
    assert 'phonectl_http_request_duration_seconds_sum{method="GET",path="/health"} 1' in lines
    assert 'phonectl_http_request_duration_seconds_count{method="GET",path="/health"} 2' in lines
    # gauge
    assert "# TYPE phonectl_custom_gauge gauge" in lines
    assert 'phonectl_custom_gauge{k="v"} 42' in lines
    # HELP 行存在且每个 TYPE 前有 HELP
    for name in ("phonectl_http_requests_total", "phonectl_http_request_duration_seconds", "phonectl_custom_gauge"):
        assert any(ln.startswith(f"# HELP {name} ") for ln in lines), name
    # snapshot 可 JSON 化
    snap = m.snapshot()
    assert snap["service"] == "control"
    rows = snap["counters"]["phonectl_http_requests_total"]
    assert any(r["labels"] == {"method": "GET", "path": "/health", "status": "200"} and r["value"] == 2 for r in rows)
    assert any(r["labels"] == {"method": "POST", "path": "/devices/{device_id}/tap", "status": "401"} and r["value"] == 1 for r in rows)
    assert CONTENT_TYPE.startswith("text/plain; version=0.0.4")


def test_metrics_thread_safety_counters():
    m = Metrics("t")
    def worker():
        for _ in range(500):
            m.inc("c", 1, labels={"k": "v"})
    ts = [threading.Thread(target=worker) for _ in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert m.snapshot()["counters"]["c"] == [{"labels": {"k": "v"}, "value": 2000}]


def test_control_plane_metrics_endpoint_public_and_route_templates(tmp_path: Path):
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path, token="master-tok")
    cfg.ensure_dirs()
    st = AppState(cfg, pool=DevicePool([FakeDriver("fake-1")]), chain=PerceiveChain([TreePerceiver()]))
    st.refresh_devices()
    app = create_control_app(st, "master-tok")
    c = TestClient(app)
    H = {"X-PhoneCtl-Token": "master-tok"}
    assert c.get("/health").status_code == 200
    assert c.get("/devices").status_code == 401
    assert c.get("/devices", headers=H).status_code == 200
    assert c.get("/devices/fake-1/observe", headers=H).status_code == 200
    assert c.get("/no-such-route").status_code == 404
    # /metrics 无需 token（与 /health 一致）
    r = c.get("/metrics")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/plain")
    body = r.text
    assert 'phonectl_info{service="control",version="' in body
    assert '# TYPE phonectl_http_requests_total counter' in body
    assert 'phonectl_http_requests_total{method="GET",path="/health",status="200"} 1' in body
    assert 'phonectl_http_requests_total{method="GET",path="/devices",status="401"} 1' in body
    assert 'phonectl_http_requests_total{method="GET",path="/devices",status="200"} 1' in body
    # 路径用路由模板（高基数防爆），未匹配路由统一 unmatched
    assert 'phonectl_http_requests_total{method="GET",path="/devices/{device_id}/observe",status="200"} 1' in body
    assert 'phonectl_http_requests_total{method="GET",path="unmatched",status="404"} 1' in body
    assert "phonectl_http_request_duration_seconds_sum" in body
    assert "phonectl_http_request_duration_seconds_count" in body
    assert any(ln.startswith("phonectl_uptime_seconds ") for ln in body.splitlines())
    # 第二次抓取：上一次 /metrics 抓取被计入
    body2 = c.get("/metrics").text
    assert 'phonectl_http_requests_total{method="GET",path="/metrics",status="200"} 1' in body2


def test_audit_service_exposes_metrics(tmp_path: Path):
    app = create_audit_app(admin_token="adm", db_path=str(tmp_path / "a.db"))
    c = TestClient(app)
    assert c.get("/health").status_code == 200
    H = {"X-Audit-Admin-Token": "adm"}
    assert c.post("/events", headers=H, json={"service": "cloud", "action": "http.post"}).status_code == 200
    body = c.get("/metrics").text
    assert 'phonectl_info{service="audit",version="0.1.0"} 1' in body
    assert 'phonectl_http_requests_total{method="POST",path="/events",status="200"} 1' in body
    assert 'phonectl_http_requests_total{method="GET",path="/health",status="200"} 1' in body


def test_all_services_expose_metrics_endpoints(tmp_path: Path):
    class FakeOCR:
        name = "fake-ocr"

        def available(self):
            return True

    apps = {
        "cloud": create_cloud_app(admin_token="c", db_path=str(tmp_path / "c.db")),
        "billing": create_billing_app(admin_token="b", billing_db=str(tmp_path / "b.db"),
                                      tenant_store=TenantStore(tmp_path / "t.db"), webhook_secret="sec"),
        "licensing": create_licensing_app(db_path=str(tmp_path / "l.db"), admin_token="l"),
        "market": create_market_app(admin_token="m", db_path=str(tmp_path / "m.db")),
        "vision": create_vision_app(FakeOCR()),
    }
    for svc, app in apps.items():
        c = TestClient(app)
        r = c.get("/metrics")
        assert r.status_code == 200, svc
        assert f'phonectl_info{{service="{svc}",' in r.text, svc
        assert "# TYPE phonectl_http_requests_total counter" in r.text, svc
