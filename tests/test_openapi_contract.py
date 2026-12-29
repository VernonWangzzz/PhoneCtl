from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from phonectl.config import Config
from phonectl.devices.pool import DevicePool
from phonectl.perceive.chain import PerceiveChain
from phonectl.perceive.tree import TreePerceiver
from phonectl.server.app import create_app
from phonectl.service import AppState
from tests.conftest import FakeDriver

ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT = ROOT / "docs" / "contracts" / "openapi-core.json"


def _schema():
    cfg = Config(data_root=Path("/tmp"), templates_dir=Path("/tmp"), profiles_dir=Path("/tmp"))
    st = AppState(cfg, pool=DevicePool([FakeDriver()]), chain=PerceiveChain([TreePerceiver()]))
    r = TestClient(create_app(st, "t")).get("/openapi.json")
    assert r.status_code == 200
    return r.json()


def test_openapi_backward_compatible_with_frozen_contract():
    snap = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    schema = _schema()
    paths = schema["paths"]
    missing = []
    for path, methods in snap["paths"].items():
        if path not in paths:
            missing.append(path)
            continue
        for m in methods:
            if m not in paths[path]:
                missing.append(f"{m.upper()} {path}")
    assert not missing, f"OpenAPI 契约回归（路径/方法被移除）: {missing}"
    schemas = (schema.get("components") or {}).get("schemas") or {}
    for name, spec in snap["schemas"].items():
        assert name in schemas, f"schema {name} 缺失"
        props = set((schemas[name].get("properties") or {}).keys())
        for p in spec["properties"]:
            assert p in props, f"schema {name}.{p} 被移除"
        req = set(schemas[name].get("required") or [])
        for r in spec["required"]:
            assert r in req or r in props, f"schema {name}.{r} 被移除"
    # 核心端点必须仍存在（双重保险）
    for p, m in (("/health", "get"), ("/devices", "get"), ("/devices/{device_id}/tap", "post"),
                 ("/flows/{name}/run", "post"), ("/api/chat", "post"), ("/schedules", "get"),
                 ("/agents/{agent_id}/call", "post")):
        assert p in paths and m in paths[p], f"{m.upper()} {p} 缺失"
    # 冻结快照本身包含足够覆盖
    assert len(snap["paths"]) >= 50 and "TapIn" in snap["schemas"] and "ChatIn" in snap["schemas"]
