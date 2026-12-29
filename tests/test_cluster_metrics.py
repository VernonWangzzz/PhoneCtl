"""tests/test_cluster_metrics.py — /metrics gauge_provider 与集群 gauge。"""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from phonectl.metrics import install_metrics


def test_metrics_gauge_provider():
    app = FastAPI()

    def provider():
        return {"phonectl_cluster_enabled": 1.0, "phonectl_cluster_replicas": 2.0}

    install_metrics(app, "control", "0.1.0", gauge_provider=provider)
    c = TestClient(app)
    text = c.get("/metrics").text
    assert "phonectl_cluster_enabled 1" in text
    assert "phonectl_cluster_replicas 2" in text
    assert "phonectl_info" in text
