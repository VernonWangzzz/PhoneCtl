from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from phonectl.config import Config
from phonectl.devices.pool import DevicePool
from phonectl.perceive.chain import PerceiveChain
from phonectl.perceive.tree import TreePerceiver
from phonectl.server.app import create_app
from phonectl.service import AppState
from tests.conftest import FakeDriver

TOKEN = "test-token"


def test_openapi_contains_core_paths_and_tags():
    cfg = Config(data_root=__import__("pathlib").Path("/tmp"), templates_dir=__import__("pathlib").Path("/tmp"),
                 profiles_dir=__import__("pathlib").Path("/tmp"))
    st = AppState(cfg, pool=DevicePool([FakeDriver()]), chain=PerceiveChain([TreePerceiver()]))
    c = TestClient(create_app(st, TOKEN))
    r = c.get("/openapi.json")
    assert r.status_code == 200
    schema = r.json()
    assert schema["openapi"].startswith("3.")
    assert "phone-ctl 控制面 API" in schema["info"]["description"]
    paths = schema["paths"]
    for expected in ("/health", "/devices", "/agents", "/agents/{agent_id}/call",
                     "/flows", "/api/chat"):
        assert expected in paths, expected
    assert "/agent/v2/ws" not in paths, "WebSocket 路由不在 OpenAPI paths 中（文档见 docs/protocol/agent-v1.md）"
    assert paths["/agents"]["get"]["tags"] == ["agents"]
    assert paths["/devices"]["get"]["tags"] == ["devices"]
    assert paths["/health"]["get"]["tags"] == ["ops"]
