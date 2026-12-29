"""iPhone WDA 修复引导：诊断分类 + `/devices/{id}/guide` + `/repair` 带 guide + 前端引导静态断言。"""
from __future__ import annotations

import json
import sys
import shutil as _shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from phonectl import doctor, wda_guide
from phonectl.config import Config
from phonectl.devices.pool import DevicePool
from phonectl.models import Device
from phonectl.perceive.chain import PerceiveChain
from phonectl.perceive.tree import TreePerceiver
from phonectl.server.app import create_app
from phonectl.service import AppState
from tests.conftest import FakeDriver

REPO = Path(__file__).resolve().parents[1]
UDID = "00008030-001A2B3C4D5E001E"
TOKEN = "test-token"
H = {"X-PhoneCtl-Token": TOKEN}

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="WDA 诊断/修复仅 macOS")


def _state_dir(tmp_path: Path, *, config: dict | None = None, jobs: list[dict] | None = None) -> Path:
    sd = tmp_path / "iu-state"
    (sd / "jobs").mkdir(parents=True, exist_ok=True)
    (sd / "logs").mkdir(parents=True, exist_ok=True)
    if config is not None:
        (sd / "config.json").write_text(json.dumps(config), encoding="utf-8")
    for j in (jobs or []):
        jid = j["id"]
        jj = {"id": jid, "action": j.get("action", "start"), "state": j.get("state", "failed"),
              "created_at": j.get("created_at", "2026-12-28T11:00:00Z"),
              "completed_at": j.get("completed_at"),
              "error": j.get("error", ""), "config": j.get("config", {"udid": UDID}),
              "log_path": str(sd / "logs" / f"{jid}.log")}
        (sd / "jobs" / f"{jid}.json").write_text(json.dumps(jj), encoding="utf-8")
        (sd / "logs" / f"{jid}.log").write_text(j.get("log", "** TEST EXECUTE FAILED **\n"), encoding="utf-8")
    return sd


def _cfg(tmp_path: Path, sd: Path) -> Config:
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path)
    cfg.iphone_use_state = sd
    return cfg


CFG_OK = {"udid": UDID, "team_id": "TEAM123", "bundle_id": "com.example.wda", "local_port": 18110}


def test_diagnose_ok(tmp_path):
    sd = _state_dir(tmp_path, config=CFG_OK)
    g = wda_guide.diagnose(_cfg(tmp_path, sd), device_id=UDID, probe=lambda u, t: (True, "HTTP 200"))
    assert g["ok"] and g["code"] == "ok" and g["steps"] == [] and g["actions"][0]["id"] == "refresh"
    assert g["wda_url"].endswith(":18110")


def test_diagnose_profile_untrusted_real_error(tmp_path):
    err = ("WDA runner or USB forward exited; inspect the log tail and start again.")
    log = ("Unable to launch com.example.phonectl.wda.xctrunner because it has an invalid code signature, "
           "inadequate entitlements or its profile has not been explicitly trusted by the user.\n"
           "** TEST EXECUTE FAILED **\n")
    sd = _state_dir(tmp_path, config=CFG_OK, jobs=[{"id": "j1", "state": "failed", "error": err, "log": log}])
    g = wda_guide.diagnose(_cfg(tmp_path, sd), device_id=UDID, probe=lambda u, t: (False, "refused"))
    assert g["ok"] is False and g["code"] == "profile_untrusted"
    steps = "\n".join(g["steps"])
    assert "VPN 与设备管理" in steps and "信任" in steps and "phonectl repair --rebuild" in steps
    assert "CoreDevice" in steps
    ids = [a["id"] for a in g["actions"]]
    assert ids == ["retry", "rebuild", "refresh", "copy_cmd"]
    assert g["last_job"]["id"] == "j1" and "invalid code signature" in g["last_job"]["log_tail"]
    assert g["command"] == "phonectl repair --rebuild"


def test_diagnose_not_configured(tmp_path):
    sd = _state_dir(tmp_path)
    g = wda_guide.diagnose(_cfg(tmp_path, sd), device_id=UDID, probe=lambda u, t: (False, ""))
    assert g["code"] == "not_configured" and g["configured"] is False
    assert "config.json" in "\n".join(g["steps"])


def test_diagnose_wda_starting(tmp_path):
    sd = _state_dir(tmp_path, config=CFG_OK, jobs=[{"id": "run1", "state": "running", "created_at": "2026-12-28T11:10:00Z"}])
    g = wda_guide.diagnose(_cfg(tmp_path, sd), device_id=UDID, probe=lambda u, t: (False, ""))
    assert g["code"] == "wda_starting" and [a["id"] for a in g["actions"]] == ["refresh"]


def test_diagnose_env_missing(tmp_path, monkeypatch):
    real_which = wda_guide.shutil.which
    sd = _state_dir(tmp_path, config=CFG_OK, jobs=[{"id": "j2", "error": "boom exploded", "log": "generic"}])
    cfg = _cfg(tmp_path, sd)
    monkeypatch.setattr(wda_guide.shutil, "which", lambda n: None if n == "xcodebuild" else real_which(n))
    assert wda_guide.diagnose(cfg, device_id=UDID, probe=lambda u, t: (False, ""))["code"] == "xcode_missing"
    monkeypatch.setattr(wda_guide.shutil, "which", lambda n: None if n in ("node", "npm") else real_which(n))
    assert wda_guide.diagnose(cfg, device_id=UDID, probe=lambda u, t: (False, ""))["code"] == "node_missing"
    monkeypatch.setattr(wda_guide.shutil, "which", real_which)
    assert wda_guide.diagnose(cfg, device_id=UDID, probe=lambda u, t: (False, ""))["code"] == "job_failed"


def test_diagnose_busy_locked_unsupported(tmp_path):
    for err, want in (("device_busy: occupied", "device_busy"), ("phone_locked", "phone_locked")):
        sd = _state_dir(tmp_path / want, config=CFG_OK, jobs=[{"id": "j", "error": err, "log": err}])
        g = wda_guide.diagnose(_cfg(tmp_path / want, sd), device_id=UDID, probe=lambda u, t: (False, ""))
        assert g["code"] == want
    sd = _state_dir(tmp_path / "unsup", config=CFG_OK)
    g = wda_guide.diagnose(_cfg(tmp_path / "unsup", sd), device_id=UDID, is_mac=False)
    assert g["code"] == "unsupported" and g["actions"] == [{"id": "refresh", "label": "刷新诊断"}]


def test_diagnose_unreachable_without_jobs(tmp_path):
    sd = _state_dir(tmp_path, config=CFG_OK)
    g = wda_guide.diagnose(_cfg(tmp_path, sd), device_id=UDID, probe=lambda u, t: (False, "Connection refused"))
    assert g["code"] == "wda_unreachable" and g["last_job"] is None
    assert "18110" in g["title"] or "18110" in g["detail"] or "WDA" in g["title"]


def test_last_job_filters_by_udid_and_prefers_latest(tmp_path):
    sd = _state_dir(tmp_path, config=CFG_OK, jobs=[
        {"id": "old", "created_at": "2026-12-28T10:00:00Z", "error": "old"},
        {"id": "new", "created_at": "2026-12-28T11:00:00Z", "error": "new"},
        {"id": "other", "created_at": "2026-12-28T12:00:00Z", "error": "other", "config": {"udid": "OTHER"}},
    ])
    j = wda_guide.last_job(sd, udid=UDID)
    assert j["id"] == "new"
    assert wda_guide.last_job(sd)["id"] == "other"


def test_config_local_port_sets_wda_url(tmp_path, monkeypatch):
    monkeypatch.delenv("PHONECTL_WDA_URL", raising=False)
    sd = _state_dir(tmp_path, config={**CFG_OK, "local_port": 18222})
    g = wda_guide.diagnose(_cfg(tmp_path, sd), device_id=UDID, probe=lambda u, t: (False, ""))
    assert g["wda_url"] == "http://127.0.0.1:18222"


# ---------------------------------------------------------------- API
class NeedsRepairDriver(FakeDriver):
    def __init__(self, device_id: str = "fake-1"):
        super().__init__(device_id=device_id)
        self.repair_calls: list[tuple[bool, str]] = []

    def list_devices(self):
        return [Device(id=self.device_id, platform="ios", state="needs_repair", name="FakePhone")]

    def repair(self, rebuild: bool = False, device_id: str = "") -> bool:
        self.repair_calls.append((bool(rebuild), device_id))
        return False


def _app(tmp_path: Path, monkeypatch) -> tuple[TestClient, NeedsRepairDriver]:
    monkeypatch.setenv("PHONECTL_WDA_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("PHONECTL_DATA", str(tmp_path))
    sd = _state_dir(tmp_path, config=CFG_OK)
    cfg = _cfg(tmp_path, sd)
    cfg.ensure_dirs()
    drv = NeedsRepairDriver("dev-ios-1")
    state = AppState(cfg, pool=DevicePool([drv]), chain=PerceiveChain([TreePerceiver()]))
    state.refresh_devices()
    return TestClient(create_app(state, TOKEN)), drv


def test_api_guide_and_repair_include_guide(tmp_path, monkeypatch):
    client, drv = _app(tmp_path, monkeypatch)
    assert client.get("/devices/dev-ios-1/guide").status_code == 401
    r = client.get("/devices/dev-ios-1/guide", headers=H)
    assert r.status_code == 200, r.text
    g = r.json()
    assert g["platform"] == "ios" and g["state"] == "needs_repair" and g["code"]
    assert isinstance(g["steps"], list) and isinstance(g["actions"], list)
    assert client.get("/devices/nope/guide", headers=H).status_code == 404

    # repair 失败时响应带 guide（前端据此打开引导弹层）
    r2 = client.post("/devices/dev-ios-1/repair", headers=H)
    assert r2.status_code == 200
    d = r2.json()
    assert d["ok"] is False and drv.repair_calls == [(False, "dev-ios-1")]
    assert "guide" in d and d["guide"]["code"] and d["guide"]["device_id"] == "dev-ios-1"
    # rebuild 透传
    r3 = client.post("/devices/dev-ios-1/repair?rebuild=true", headers=H)
    assert r3.json()["rebuild"] is True and drv.repair_calls[-1] == (True, "dev-ios-1")


# ---------------------------------------------------------------- doctor hint + 前端
def test_doctor_wda_failure_has_guide_hint(tmp_path, monkeypatch):
    monkeypatch.setenv("PHONECTL_WDA_URL", "http://127.0.0.1:9")
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path)
    res = doctor.collect_checks(cfg, probe_wda=True, probe_vision=False)
    wda = [c for c in res["checks"] if c["name"] == "wda"][0]
    assert wda["ok"] is False
    assert "WDA 修复引导" in (wda.get("hint") or "") and "repair --rebuild" in (wda.get("hint") or "")


def test_web_wda_guide_wiring():
    idx = (REPO / "web" / "index.html").read_text(encoding="utf-8")
    js = (REPO / "web" / "js" / "wda-guide.js").read_text(encoding="utf-8")
    dev = (REPO / "web" / "js" / "devices.js").read_text(encoding="utf-8")
    act = (REPO / "web" / "js" / "actions.js").read_text(encoding="utf-8")
    mainjs = (REPO / "web" / "js" / "main.js").read_text(encoding="utf-8")
    assert 'id="wdaGuideDlg"' in idx and 'id="wgTitle"' in idx and 'id="wgSteps"' in idx
    assert "initWdaGuide();" in mainjs
    assert "WDA 修复引导" in dev and "needs_repair" in dev and "openWdaGuide(d.id)" in dev
    assert "openWdaGuide(id, r.guide)" in act
    assert "/devices/${encodeURIComponent(currentId)}/guide" in js
    assert "'?rebuild=true'" in js and "rebuild ? '?rebuild=true'" in js
    assert "copy_udid" in js
    assert "http://" not in js and "https://" not in js  # test_web_no_external_links 约束

def test_device_not_registered_classification(tmp_path):
    """真实日志：设备未注册到团队 / Provisioning profile 不含设备 → 应引导走 CoreDevice（而不是重建 WDA）。"""
    log = ("/Users/x/WebDriverAgent.xcodeproj: error: Device TestPhone is not registered to your team "
           "Example Corp (ABCDE12345). Devices must be registered in order to run your code, but you do not "
           "have permission to register them. (in target 'WebDriverAgentRunner' from project 'WebDriverAgent')\n"
           "Provisioning profile \"iOS Team Provisioning Profile: *\" doesn't include the currently selected "
           "device \"TestPhone\" (identifier 00008030-002F6A7B8C9D002E).\n** TEST BUILD FAILED **\n"
           "xcodebuild exited with code 65; inspect the redacted log tail.\n")
    sd = _state_dir(tmp_path, config=CFG_OK, jobs=[{
        "id": "j-build", "action": "build", "state": "failed", "created_at": "2026-12-28T03:22:03Z",
        "error": "xcodebuild exited with code 65; inspect the redacted log tail.", "log": log}])
    g = wda_guide.diagnose(_cfg(tmp_path, sd), device_id=UDID, probe=lambda u, t: (False, "refused"))
    assert g["code"] == "device_not_registered"
    steps = "\n".join(g["steps"])
    assert "CoreDevice" in steps and "Apple Developer" in steps and "UDID" in steps
    assert [a["id"] for a in g["actions"]] == ["refresh", "copy_udid"]
    assert "not registered" in g["last_job"]["log_tail"]


def test_per_device_state_dir_and_port(tmp_path):
    """多 iPhone：额外设备的 state 在 data_root/iphone-use-devices/<udid>/，诊断必须用它自己的 local_port。"""
    cfg_ok = {**CFG_OK, "udid": "UDID-MAIN", "local_port": 18110}
    sd_main = _state_dir(tmp_path / "main", config=cfg_ok)
    dev_b = "00008030-002F6A7B8C9D002E"
    per = tmp_path / "iphone-use-devices" / dev_b
    (per / "jobs").mkdir(parents=True)
    (per / "logs").mkdir(parents=True)
    (per / "config.json").write_text(json.dumps({**CFG_OK, "udid": dev_b, "local_port": 18111}), encoding="utf-8")
    (per / "jobs" / "b1.json").write_text(json.dumps({
        "id": "b1", "action": "build", "state": "failed", "created_at": "2026-12-28T03:22:03Z",
        "error": "xcodebuild exited with code 65", "config": {"udid": dev_b},
        "log_path": str(per / "logs" / "b1.log")}), encoding="utf-8")
    (per / "logs" / "b1.log").write_text("Device TestPhoneB is not registered to your team TEAM.\n", encoding="utf-8")
    cfg = _cfg(tmp_path, sd_main)
    cfg.data_root = tmp_path
    # 18110 可达（主设备 WDA 在跑），18111 不可达（这台设备的 WDA 没起）→ 不能误报 ok
    probe = lambda url, t: ("18110" in url, "HTTP 200" if "18110" in url else "refused")
    gb = wda_guide.diagnose(cfg, device_id=dev_b, probe=probe)
    assert gb["wda_url"].endswith(":18111") and gb["wda_reachable"] is False
    assert gb["code"] == "device_not_registered" and gb["state_dir"] == str(per)
    assert gb["last_job"]["id"] == "b1"
    ga = wda_guide.diagnose(cfg, device_id="UDID-MAIN", probe=probe)
    assert ga["wda_url"].endswith(":18110") and ga["code"] == "ok"
