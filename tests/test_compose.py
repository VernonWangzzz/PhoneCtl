from __future__ import annotations

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def load_compose():
    return yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))


def test_docker_compose_services_and_env():
    data = load_compose()
    svcs = data["services"]
    assert {"vision", "control", "cloud", "billing", "audit", "licensing", "market", "postgres"} <= set(svcs)
    assert "phone_ctl_data" in data["volumes"] and "pgdata" in data["volumes"]
    assert svcs["postgres"]["image"] == "postgres:16-alpine"
    assert svcs["postgres"]["healthcheck"]["test"][1].startswith("pg_isready")
    # 各控制/服务都可切 Postgres（默认 sqlite 不改变现有行为）
    for name in ("control", "cloud", "billing", "audit", "licensing", "market"):
        assert svcs[name]["environment"]["PHONECTL_DB_BACKEND"] == "${PHONECTL_DB_BACKEND:-sqlite}"
        assert "PHONECTL_POSTGRES_DSN" in svcs[name]["environment"]
    # 每个服务都映射到 127.0.0.1 并配置健康检查
    for name in ("vision", "control", "cloud", "billing", "audit", "licensing", "market"):
        s = svcs[name]
        assert s.get("ports") and all(str(p).startswith("127.0.0.1:") for p in s["ports"]), name
        assert "healthcheck" in s and "test" in s["healthcheck"], name
    ctl = svcs["control"]
    env = ctl["environment"]
    assert env["PHONECTL_HOST"] == "0.0.0.0"
    assert env["PHONECTL_HTTP_PORT"] == "8840"
    assert env["PHONECTL_VISION_URL"] == "http://vision:8850"
    assert env["PHONECTL_DATA"] == "/data"
    assert env["PHONECTL_TENANT_DB"] == "/data/tenants.db"
    assert env["PHONECTL_CLOUD_DB"] == "/data/tenants.db"
    assert env["PHONECTL_AUDIT_DB"] == "/data/audit.db"
    assert "phone_ctl_data:/data" in ctl["volumes"]
    assert svcs["cloud"]["environment"]["PHONECTL_CLOUD_HOST"] == "0.0.0.0"
    assert svcs["billing"]["environment"]["PHONECTL_BILLING_HOST"] == "0.0.0.0"
    assert svcs["audit"]["environment"]["PHONECTL_AUDIT_HOST"] == "0.0.0.0"
    assert svcs["vision"]["environment"]["PHONECTL_VISION_HOST"] == "0.0.0.0"
    assert svcs["vision"]["environment"]["PHONECTL_VISION_WARMUP"] == "1"
    vision_df = (ROOT / "services" / "vision" / "Dockerfile").read_text(encoding="utf-8")
    assert "PHONECTL_VISION_WARMUP=1" in vision_df
    assert svcs["market"]["environment"]["PHONECTL_MARKET_HOST"] == "0.0.0.0"
    assert svcs["market"]["environment"]["PHONECTL_MARKET_DB"] == "/data/market.db"
    assert svcs["cloud"]["environment"]["PHONECTL_CLOUD_DB"] == "/data/tenants.db"
    assert svcs["billing"]["environment"]["PHONECTL_TENANT_DB"] == "/data/tenants.db"
    # 共享 data volume 的写权限一致
    for name in ("control", "cloud", "billing", "audit", "licensing", "market"):
        assert "phone_ctl_data:/data" in svcs[name]["volumes"], name


def test_dockerfile_and_env_example():
    df = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "python:3.13-slim" in df and "pip install" in df
    assert 'CMD ["python", "-m", "phonectl", "serve"]' in df
    assert "EXPOSE 8840" in df and "COPY phonectl" in df
    ex = (ROOT / ".env.example").read_text(encoding="utf-8")
    for k in ("PHONECTL_TOKEN=", "PHONECTL_CLOUD_ADMIN_TOKEN=", "PHONECTL_BILLING_ADMIN_TOKEN=",
              "PHONECTL_AUDIT_ADMIN_TOKEN=", "PHONECTL_BILLING_WEBHOOK_SECRET=", "PHONECTL_MARKET_ADMIN_TOKEN=",
              "PHONECTL_LICENSE_ADMIN_TOKEN=", "PHONECTL_SCRIPT_HMAC_SECRET=", "PHONECTL_SCRIPT_SESSION_TTL="):
        assert k in ex
    svcs = load_compose()["services"]
    assert svcs["licensing"]["environment"]["PHONECTL_LICENSE_ADMIN_TOKEN"] == "${PHONECTL_LICENSE_ADMIN_TOKEN:-}"
    assert svcs["licensing"]["environment"]["PHONECTL_SCRIPT_SESSION_TTL"] == "${PHONECTL_SCRIPT_SESSION_TTL:-300}"
    assert "change-me" not in ex  # 占位提示不应直接写进 compose 默认值之外的真实 secret
    assert "replace-with-" in ex


def test_config_host_port_env(monkeypatch):
    from phonectl.config import Config

    monkeypatch.setenv("PHONECTL_HOST", "0.0.0.0")
    monkeypatch.setenv("PHONECTL_HTTP_PORT", "9880")
    monkeypatch.setenv("PHONECTL_MCP_PORT", "9881")
    cfg = Config()
    assert cfg.host == "0.0.0.0" and cfg.http_port == 9880 and cfg.mcp_port == 9881
    monkeypatch.delenv("PHONECTL_HOST", raising=False)
    monkeypatch.delenv("PHONECTL_HTTP_PORT", raising=False)
    monkeypatch.delenv("PHONECTL_MCP_PORT", raising=False)
    cfg2 = Config()
    assert cfg2.host == "127.0.0.1" and cfg2.http_port == 8840 and cfg2.mcp_port == 8841


@pytest.mark.skipif(not __import__("shutil").which("docker"), reason="docker 不可用")
def test_docker_compose_config_valid_if_docker_available():
    import subprocess

    r = subprocess.run(["docker", "compose", "config", "-q"], cwd=ROOT, capture_output=True, text=True, timeout=30)
    if r.returncode != 0 and "unknown shorthand" in (r.stderr or ""):
        pytest.skip("docker compose plugin 不可用")
    assert r.returncode == 0, r.stderr


def test_cluster_compose_services_and_env():
    data = yaml.safe_load((ROOT / "docker-compose.cluster.yml").read_text(encoding="utf-8"))
    svcs = data["services"]
    assert {"postgres", "redis", "control-a", "control-b", "gateway"} <= set(svcs)
    assert svcs["postgres"]["image"] == "postgres:16-alpine"
    assert svcs["redis"]["image"] == "redis:7-alpine"
    for name, rid in (("control-a", "control-a"), ("control-b", "control-b")):
        env = svcs[name]["environment"]
        assert env["PHONECTL_DB_BACKEND"] == "postgres"
        assert env["PHONECTL_REPLICA_ID"] == rid
        assert env["PHONECTL_REDIS_URL"] == "redis://redis:6379"
        assert env["PHONECTL_REPLICA_URL"] == f"http://{rid}:8840"
        assert "healthcheck" in svcs[name]
    gw = svcs["gateway"]
    cmd = " ".join(str(x) for x in gw["command"])
    assert "--redis-url" in cmd and "http://control-a:8840,http://control-b:8840" in cmd
    assert "healthcheck" in gw
    assert {"pcpgdata", "pcdata-a", "pcdata-b"} <= set(data["volumes"])
