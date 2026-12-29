from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path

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
H = {"X-PhoneCtl-Token": TOKEN}


@pytest.fixture
def env(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("PHONECTL_WDA_URL", "http://127.0.0.1:9")
    monkeypatch.delenv("PHONECTL_UPDATE_MANIFEST", raising=False)
    monkeypatch.delenv("PHONECTL_LLM_API_KEY", raising=False)
    monkeypatch.delenv("PHONECTL_LLM_BASE_URL", raising=False)
    monkeypatch.delenv("PHONECTL_LLM_MODEL", raising=False)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("DEEPSEEK_BASE_URL", raising=False)
    monkeypatch.setenv("PHONECTL_DATA", str(tmp_path))
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path)
    cfg.ensure_dirs()
    state = AppState(cfg, pool=DevicePool([FakeDriver()]), chain=PerceiveChain([TreePerceiver()]))
    state.refresh_devices()
    app = create_app(state, TOKEN)
    return {"client": TestClient(app), "state": state, "tmp": tmp_path}


def test_client_status_requires_token(env):
    r = env["client"].get("/client/status")
    assert r.status_code == 401


def test_client_status_shape_and_checks(env):
    r = env["client"].get("/client/status", headers=H)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["ok"] is True and d["version"] and d["platform"]
    assert d["frozen"] is False and d["data_root"] == str(env["tmp"])
    assert d["token_configured"] is True
    by = {c["name"]: c for c in d["checks"]}
    for n in ("android_adb", "ffmpeg", "scrcpy_server", "bundled_assets", "client_mode", "python"):
        assert n in by, n
    assert d["update"]["manifest_configured"] is False and d["update"]["available"] is False
    assert d["llm"]["configured"] is False


def test_client_status_reports_missing_tools(env, monkeypatch):
    from phonectl import bins

    monkeypatch.setattr(bins, "resolve", lambda name: None)
    d = env["client"].get("/client/status", headers=H).json()
    by = {c["name"]: c for c in d["checks"]}
    assert by["android_adb"]["ok"] is False and ("brew install" in by["android_adb"]["hint"] or "winget" in by["android_adb"]["hint"])
    assert by["ffmpeg"]["ok"] is False


def test_client_status_offline_manifest_no_crash(env, monkeypatch):
    monkeypatch.setenv("PHONECTL_UPDATE_MANIFEST", "http://127.0.0.1:9/manifest.json")
    r = env["client"].get("/client/status", headers=H)
    assert r.status_code == 200
    u = r.json()["update"]
    assert u["manifest_configured"] is True and u["available"] is False and u.get("error")


def test_client_status_reads_local_manifest(env, monkeypatch):
    manifest = env["tmp"] / "manifest.json"
    manifest.write_text(json.dumps({"latest": "9.9.9", "notes": "big", "downloads": {}}), encoding="utf-8")
    monkeypatch.setenv("PHONECTL_UPDATE_MANIFEST", str(manifest))
    u = env["client"].get("/client/status", headers=H).json()["update"]
    assert u["available"] is True and u["latest"] == "9.9.9" and u["notes"] == "big"


def test_client_llm_put_writes_0600_and_hides_key(env):
    r = env["client"].put("/client/llm", headers=H,
                          json={"api_key": "sk-secret-abcd", "base_url": "https://api.deepseek.com", "model": "deepseek-chat"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["configured"] is True and d["source"] == "file" and d["key_tail"] == "abcd"
    assert "sk-secret-abcd" not in json.dumps(d)
    f = env["tmp"] / "llm.json"
    assert f.is_file()
    if sys.platform != "win32":
        assert stat.S_IMODE(f.stat().st_mode) == 0o600
    assert json.loads(f.read_text())["api_key"] == "sk-secret-abcd"
    # 再 PUT 不带 key：保留原 key，可改 model
    d2 = env["client"].put("/client/llm", headers=H, json={"api_key": "", "model": "deepseek-reasoner"}).json()
    assert d2["configured"] is True and d2["model"] == "deepseek-reasoner" and d2["key_tail"] == "abcd"
    assert json.loads(f.read_text())["api_key"] == "sk-secret-abcd"
    # GET 永不回显明文
    g = env["client"].get("/client/llm", headers=H).json()
    assert "sk-secret-abcd" not in json.dumps(g)
    assert g["key_tail"] == "abcd"


def test_client_llm_requires_token(env):
    assert env["client"].get("/client/llm").status_code == 401
    assert env["client"].put("/client/llm", json={"api_key": "x"}).status_code == 401


def test_client_status_reflects_llm_from_file_in_from_env(env, monkeypatch):
    """llm.json 里的 key 能被 LlmConfig.from_env 读到（env 优先）。"""
    from phonectl.ai.llm import LlmConfig, save_llm_settings

    save_llm_settings({"api_key": "sk-file-1234", "base_url": "https://example.test/v1", "model": "m1"}, env["tmp"])
    monkeypatch.setenv("PHONECTL_DATA", str(env["tmp"]))
    cfg = LlmConfig.from_env()
    assert cfg.api_key == "sk-file-1234" and cfg.base_url == "https://example.test/v1" and cfg.model == "m1"
    monkeypatch.setenv("PHONECTL_LLM_API_KEY", "sk-env-9999")
    assert LlmConfig.from_env().api_key == "sk-env-9999"


def test_llm_settings_defaults_to_deepseek_when_only_key(env, monkeypatch):
    from phonectl.ai.llm import LlmConfig, save_llm_settings

    p = env["tmp"] / "llm.json"
    p.write_text(json.dumps({"api_key": "sk-only-key"}), encoding="utf-8")
    monkeypatch.setenv("PHONECTL_DATA", str(env["tmp"]))
    cfg = LlmConfig.from_env()
    assert cfg.base_url == "https://api.deepseek.com" and cfg.model == "deepseek-chat"
    assert save_llm_settings({"api_key": "k"}, env["tmp"]).is_file()


def test_llm_settings_public_shows_env_source(env, monkeypatch):
    from phonectl.ai.llm import llm_settings_public

    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-envkey-wxyz")
    v = llm_settings_public(env["tmp"])
    assert v["configured"] is True and v["source"] == "env" and v["key_tail"] == "wxyz"
    assert "sk-envkey-wxyz" not in json.dumps(v)


def test_client_routes_reject_tenant_principal(env, monkeypatch, tmp_path):
    """租户 key（pck_）不能读客户端状态（master_only）。"""
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from services.cloud.tenant_store import TenantStore

    store = TenantStore(env["tmp"] / "tenants.db")
    t = store.create_tenant("acme")
    key = store.create_key(t["id"], role="operator")["key"]
    app = create_app(env["state"], TOKEN, tenant_store=store)
    r = TestClient(app).get("/client/status", headers={"X-API-Key": key})
    assert r.status_code == 403 and r.json()["detail"] == "master_only"


# ---------------------------------------------------------------- 更新（M4）
def test_client_update_check_download_and_apply_refusal(env, monkeypatch):
    import hashlib

    from phonectl import upgrade

    payload = b"update-bytes" * 100
    art = env["tmp"] / "PhoneCtl-9.9.9.dmg"
    art.write_bytes(payload)
    manifest = {"latest": "9.9.9", "notes": "big", "downloads": {upgrade.platform_key(): {
        "url": art.as_uri(), "sha256": hashlib.sha256(payload).hexdigest(), "size": len(payload)}}}
    mp = env["tmp"] / "manifest.json"
    mp.write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setenv("PHONECTL_UPDATE_MANIFEST", str(mp))
    c = env["client"]

    d = c.get("/client/update", headers=H).json()
    assert d["ok"] is True and d["update_available"] is True and d["latest"] == "9.9.9"
    assert d["manifest_configured"] is True and d["frozen"] is False and d["downloaded"] is None
    assert d["artifact"]["sha256"] == hashlib.sha256(payload).hexdigest()

    dl = c.post("/client/update/download", headers=H)
    assert dl.status_code == 200, dl.text
    dd = dl.json()
    p = Path(dd["path"])
    assert p.parent == env["tmp"] / "updates" and p.read_bytes() == payload
    assert dd["sha256"] == hashlib.sha256(payload).hexdigest() and dd["latest"] == "9.9.9"

    d2 = c.get("/client/update", headers=H).json()
    assert d2["downloaded"]["name"] == p.name and d2["downloaded"]["size"] == len(payload)

    ap = c.post("/client/update/apply", headers=H, json={})
    assert ap.status_code == 400 and "not_packaged" in ap.json()["detail"]

    bad = c.post("/client/update/apply", headers=H, json={"path": "/etc/passwd"})
    assert bad.status_code == 400 and "not_packaged" in bad.json()["detail"]


def test_client_update_apply_rejects_path_outside_updates_dir(env, monkeypatch):
    """打包态下也只能装 updates/ 目录里的包（防任意路径）。"""
    from phonectl import platforms as _p

    monkeypatch.setattr(_p, "is_frozen", lambda: True)
    r = env["client"].post("/client/update/apply", headers=H, json={"path": "/etc/passwd"})
    assert r.status_code == 400 and "bad_path" in r.json()["detail"]
    r2 = env["client"].post("/client/update/apply", headers=H, json={})
    assert r2.status_code == 400 and "no_package" in r2.json()["detail"]


def test_client_update_no_manifest(env, monkeypatch):
    monkeypatch.delenv("PHONECTL_UPDATE_MANIFEST", raising=False)
    d = env["client"].get("/client/update", headers=H).json()
    assert d["ok"] is False and d["error"] == "no_manifest" and d["manifest_configured"] is False
    r = env["client"].post("/client/update/download", headers=H)
    assert r.status_code == 400 and "no_manifest" in r.json()["detail"]
