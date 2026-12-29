"""tests/test_tls_and_helm.py — 内置 TLS 参数 + 反代示例 + Helm chart 校验。"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from phonectl.tls import ENV_CERT, ENV_KEY, tls_enabled, tls_uvicorn_kwargs

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy"
CHART = DEPLOY / "helm" / "phone-ctl"


def test_tls_uvicorn_kwargs_cases(tmp_path: Path, monkeypatch):
    monkeypatch.delenv(ENV_CERT, raising=False)
    monkeypatch.delenv(ENV_KEY, raising=False)
    assert tls_uvicorn_kwargs() == {} and tls_enabled() is False
    cert = tmp_path / "c.pem"
    key = tmp_path / "k.pem"
    cert.write_text("cert")
    key.write_text("key")
    # 只设一个 → fail-fast
    monkeypatch.setenv(ENV_CERT, str(cert))
    with pytest.raises(ValueError):
        tls_uvicorn_kwargs()
    monkeypatch.setenv(ENV_KEY, str(key))
    assert tls_uvicorn_kwargs() == {"ssl_certfile": str(cert), "ssl_keyfile": str(key)}
    assert tls_enabled() is True
    # 文件不存在
    monkeypatch.setenv(ENV_KEY, str(tmp_path / "missing.pem"))
    with pytest.raises(ValueError):
        tls_uvicorn_kwargs()
    # 空白等于未配置
    monkeypatch.setenv(ENV_CERT, "  ")
    monkeypatch.setenv(ENV_KEY, "")
    assert tls_uvicorn_kwargs() == {}


def test_all_entrypoints_wire_tls():
    files = [
        ROOT / "phonectl" / "cli.py",
        ROOT / "services" / "audit" / "app.py",
        ROOT / "services" / "cloud" / "app.py",
        ROOT / "services" / "billing" / "app.py",
        ROOT / "services" / "licensing" / "app.py",
        ROOT / "services" / "market" / "app.py",
        ROOT / "services" / "vision" / "app.py",
    ]
    for f in files:
        src = f.read_text(encoding="utf-8")
        assert "from phonectl.tls import tls_uvicorn_kwargs" in src, f
        assert "**tls_uvicorn_kwargs()" in src or "**tls," in src or "**tls)" in src, f


def test_reverse_proxy_examples_cover_tls_and_private_admin():
    caddy = (DEPLOY / "Caddyfile.example").read_text(encoding="utf-8")
    assert "reverse_proxy 127.0.0.1:8840" in caddy
    assert "basic_auth" in caddy and "127.0.0.1:8853" in caddy and "127.0.0.1:8852" in caddy
    assert "respond @metrics 403" in caddy
    nginx = (DEPLOY / "nginx.conf.example").read_text(encoding="utf-8")
    assert "ssl_certificate " in nginx and "ssl_certificate_key " in nginx
    assert "proxy_pass http://127.0.0.1:8840;" in nginx
    assert "Upgrade $http_upgrade" in nginx and "proxy_buffering off" in nginx
    assert "location = /metrics { deny all; }" in nginx
    assert "allow 10.0.0.0/8;" in nginx and "deny all;" in nginx
    assert "location /cloud/" in nginx and "location /licensing/" in nginx


def test_helm_chart_static_structure():
    chart_yaml = (CHART / "Chart.yaml").read_text(encoding="utf-8")
    assert "apiVersion: v2" in chart_yaml and "name: phone-ctl" in chart_yaml
    values = (CHART / "values.yaml").read_text(encoding="utf-8")
    for comp in ("control", "vision", "cloud", "billing", "audit", "licensing", "market"):
        assert f"\n  {comp}:\n" in values
    assert "existingSecret" in values and "existingClaim" in values
    for t in ("secret.yaml", "pvc.yaml", "deployments.yaml", "services.yaml", "ingress.yaml", "_helpers.tpl", "NOTES.txt"):
        assert (CHART / "templates" / t).is_file(), t
    readme = (DEPLOY / "README.md").read_text(encoding="utf-8")
    assert "未部署到真实 K8s 集群" in readme  # 如实标注


def test_helm_lint_and_template_if_available(tmp_path: Path):
    helm = os.environ.get("PHONECTL_HELM") or shutil.which("helm")
    if not helm:
        pytest.skip("helm 未安装（可用 PHONECTL_HELM=/path/to/helm 指定）")
    yaml = pytest.importorskip("yaml")
    r = subprocess.run([helm, "lint", str(CHART)], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr
    r = subprocess.run([helm, "template", "phonectl", str(CHART)], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    docs = [d for d in yaml.safe_load_all(r.stdout) if d]
    kinds = {}
    for d in docs:
        kinds.setdefault(d["kind"], []).append(d["metadata"]["name"])
    assert len(kinds.get("Deployment", [])) == 7 and len(kinds.get("Service", [])) == 7
    assert len(kinds.get("Secret", [])) == 1 and len(kinds.get("PersistentVolumeClaim", [])) == 1
    assert "Ingress" not in kinds
    deps = {d["metadata"]["name"]: d for d in docs if d["kind"] == "Deployment"}
    ctrl = deps["phonectl-phone-ctl-control"]
    cspec = ctrl["spec"]["template"]["spec"]
    cenv = {e["name"]: e.get("value", e.get("valueFrom")) for e in cspec["containers"][0]["env"]}
    assert cenv["PHONECTL_VISION_URL"] == "http://phonectl-phone-ctl-vision:8850"
    assert cenv["PHONECTL_TOKEN"] == {"secretKeyRef": {"name": "phonectl-phone-ctl-tokens", "key": "PHONECTL_TOKEN"}}
    assert cspec["volumes"][0]["persistentVolumeClaim"]["claimName"] == "phonectl-phone-ctl-data"
    assert cspec["containers"][0]["readinessProbe"]["httpGet"] == {"path": "/health", "port": "http"}
    vision = deps["phonectl-phone-ctl-vision"]["spec"]["template"]["spec"]
    assert "volumes" not in vision  # vision 不挂数据卷
    # 变体：已有 Secret/PVC + Ingress TLS
    r2 = subprocess.run([helm, "template", "phonectl", str(CHART),
                         "--set", "ingress.enabled=true", "--set", "ingress.tls.enabled=true",
                         "--set", "ingress.tls.secretName=tls-sec", "--set", "ingress.host=pc.example.com",
                         "--set", "tokens.existingSecret=ext-secret", "--set", "persistence.existingClaim=ext-pvc"],
                        capture_output=True, text=True, timeout=120)
    assert r2.returncode == 0, r2.stderr
    docs2 = [d for d in yaml.safe_load_all(r2.stdout) if d]
    kinds2 = {d["kind"] for d in docs2}
    assert "Ingress" in kinds2 and "Secret" not in kinds2 and "PersistentVolumeClaim" not in kinds2
    ing = next(d for d in docs2 if d["kind"] == "Ingress")
    assert ing["spec"]["rules"][0]["host"] == "pc.example.com"
    assert ing["spec"]["tls"][0]["secretName"] == "tls-sec"
    ctrl2 = next(d for d in docs2 if d["kind"] == "Deployment" and d["metadata"]["name"].endswith("-control"))
    env2 = {e["name"]: e.get("valueFrom") for e in ctrl2["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert env2["PHONECTL_TOKEN"]["secretKeyRef"]["name"] == "ext-secret"
    assert ctrl2["spec"]["template"]["spec"]["volumes"][0]["persistentVolumeClaim"]["claimName"] == "ext-pvc"
    # TLS 开启但没给 secretName → 渲染失败
    r3 = subprocess.run([helm, "template", "phonectl", str(CHART),
                         "--set", "ingress.enabled=true", "--set", "ingress.tls.enabled=true"],
                        capture_output=True, text=True, timeout=120)
    assert r3.returncode != 0 and "tls.secretName" in (r3.stderr + r3.stdout)
