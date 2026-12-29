from __future__ import annotations

import datetime as dt
import http.server
import importlib.util
import json
import plistlib
import socket
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("ios_sign_wizard", ROOT / "tools" / "ios-sign" / "wizard.py")
assert _spec and _spec.loader
wizard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wizard)
cert_sha1_from_pem = wizard.cert_sha1_from_pem
days_left = wizard.days_left
parse_apps_json = wizard.parse_apps_json
parse_cert_blocks = wizard.parse_cert_blocks
parse_devices_json = wizard.parse_devices_json
parse_ideviceinfo = wizard.parse_ideviceinfo
parse_identities = wizard.parse_identities
parse_profile_bytes = wizard.parse_profile_bytes
render_md = wizard.render_md
renew_command = wizard.renew_command
tcp_probe = wizard.tcp_probe
usb_hid_hint = wizard.usb_hid_hint
verdicts = wizard.verdicts
wda_status = wizard.wda_status


def test_parse_identities_and_cert_blocks():
    out = (
        '  1) F4FBC6407116BC0FA2796F5E2D4D4730931E8C64 "Apple Development: Wang  Long (3HKRUTR8V7)" '
        "(CSSMERR_TP_CERT_REVOKED)\n"
        '  2) 8450AD40B4086D432EB4938218AA577425BEFD6B "Apple Development: dev@example.com (TEAM123456)"\n'
    )
    ids = parse_identities(out)
    assert len(ids) == 2
    assert ids[0]["status"] == "invalid" and ids[0]["team"] == "3HKRUTR8V7"
    assert ids[1]["status"] == "valid" and ids[1]["team"] == "TEAM123456"
    blocks = parse_cert_blocks(
        "SHA-256 hash: ABC\nSHA-1 hash: 8450ad40b4086d432eb4938218aa577425befd6b\n"
        "-----BEGIN CERTIFICATE-----\nAAECAw==\n-----END CERTIFICATE-----\n"
    )
    assert len(blocks) == 1 and blocks[0]["sha1"] == "8450AD40B4086D432EB4938218AA577425BEFD6B"
    import base64
    import hashlib

    assert cert_sha1_from_pem(blocks[0]["pem"]) == hashlib.sha1(base64.b64decode("AAECAw==")).hexdigest().upper()


def test_parse_profile_bytes_and_days_left():
    now = dt.datetime(2026, 12, 22, 12, 0, 0)
    exp = now + dt.timedelta(days=7, hours=1)
    data = plistlib.dumps({
        "Name": "iOS Team Provisioning Profile: *", "UUID": "B8E", "TeamIdentifier": ["ABCDE12345"],
        "ExpirationDate": exp, "CreationDate": now,
        "Entitlements": {"application-identifier": "ABCDE12345.*", "get-task-allow": True},
        "ProvisionedDevices": ["UDID1", "UDID2"],
    })
    p = parse_profile_bytes(data)
    assert p["team_id"] == "ABCDE12345" and p["app_id"] == "ABCDE12345.*"
    assert p["get_task_allow"] is True and p["device_count"] == 2
    d = days_left(dt.datetime(2027, 1, 1), now=dt.datetime(2026, 12, 22))
    assert d == 10
    assert days_left("2027-02-13 08:33:05", now=dt.datetime(2026, 12, 22)) is not None
    assert parse_profile_bytes(plistlib.dumps({"Name": "x"}))["team_id"] == ""


def test_parse_devices_apps_ideviceinfo_hid():
    dev_json = {"result": {"devices": [
        {"identifier": "CORE-UUID", "deviceProperties": {"name": "设备 A 的 iPhone", "osVersionNumber": "27.3"},
         "properties": {"hardware": {"udid": "00008030-001A2B3C4D5E001E", "marketingName": "iPhone 16 Pro",
                                     "productType": "iPhone17,1", "platform": "iOS", "reality": "physical"},
                        "connection": {"transportType": "wired", "state": "connected", "pairingState": "paired"},
                        "software": {"osVersion": "27.3"}}},
        {"identifier": "SIM", "properties": {"hardware": {"reality": "simulated"}}},
    ]}}
    devs = parse_devices_json(dev_json)
    assert devs[0]["udid"] == "00008030-001A2B3C4D5E001E" and devs[0]["transport"] == "wired"
    assert devs[0]["state"] == "connected" and devs[0]["model"] == "iPhone 16 Pro"
    assert devs[1]["reality"] == "simulated"
    apps = parse_apps_json({"result": {"apps": [{"name": "WebDriverAgentRunner-Runner",
                                                 "bundleIdentifier": "com.example.phonectl.wda.xctrunner",
                                                 "version": "1.0"}]}})
    assert apps[0]["bundle_id"] == "com.example.phonectl.wda.xctrunner"
    info = parse_ideviceinfo("ProductVersion=27.3\nProductType=iPhone17,1\n")
    assert info == {"ProductVersion": "27.3", "ProductType": "iPhone17,1"}
    assert usb_hid_hint("IOUSB: Apple Internal Keyboard")["hardware_detected"] is False
    assert usb_hid_hint("IOUSB: Espressif USB JTAG/serial debug unit")["hardware_detected"] is True


def test_tcp_probe_and_wda_status_with_local_mock():
    # 本地监听端口 open
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    ok, reason = tcp_probe("127.0.0.1", port, timeout=1)
    assert ok is True and reason == "open"

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({"value": {"ready": True, "state": "success", "build": {"version": "16.14.0"},
                                         "os": {"version": "27.3"}, "ios": {"ip": "10.0.0.5"}}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            return None

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    st = wda_status(f"http://127.0.0.1:{httpd.server_address[1]}")
    httpd.shutdown()
    httpd.server_close()
    assert st and st["reachable"] and st["ready"] is True and st["ip"] == "10.0.0.5"
    # 未监听端口 closed
    srv.close()
    ok2, reason2 = tcp_probe("127.0.0.1", port, timeout=0.5)
    assert ok2 is False and reason2 in ("refused", "timeout")
    st_bad = wda_status(f"http://127.0.0.1:{port}", timeout=0.5)
    assert st_bad and st_bad["reachable"] is False and st_bad["ip"] == ""


def _base_info():
    return {
        "device": {"udid": "UDID", "transport": "wired", "state": "connected"},
        "wda": {"reachable": True, "ready": True},
        "network": {"device_ip": "10.0.0.5", "wda_port": 8100, "wda_port_reachable": False, "wda_port_reason": "timeout"},
        "wda_profile": {"device_included": True, "expires_in_days": 300},
        "identities": [{"status": "valid"}],
        "hid_hardware": {"hardware_detected": False, "matches": []},
    }


def test_verdicts_matrix():
    info = _base_info()
    v = verdicts(info)
    assert v["usb_route"] == "GO"
    assert v["offline_route_a"]["verdict"] == "NO-GO（当前条件）"
    assert any("8100" in r for r in v["offline_route_a"]["reasons"])
    assert v["signing"]["verdict"] == "GO"
    assert v["hid"]["verdict"].startswith("BLOCKED")
    # LAN 可达 → 仍标 PARTIAL（需拔线验证保活）
    info2 = _base_info()
    info2["network"]["wda_port_reachable"] = True
    v2 = verdicts(info2)
    assert v2["offline_route_a"]["verdict"].startswith("PARTIAL")
    # USB 未连接
    info3 = _base_info()
    info3["device"]["transport"] = "wireless"
    assert verdicts(info3)["usb_route"] == "NO-GO"
    # 描述文件未包含设备 / 即将过期 / 无有效证书
    info4 = _base_info()
    info4["wda_profile"] = {"device_included": False, "expires_in_days": 3}
    info4["identities"] = [{"status": "invalid"}]
    v4 = verdicts(info4)
    assert v4["signing"]["verdict"] == "ACTION_REQUIRED"
    reasons = "；".join(v4["signing"]["reasons"])
    assert "未包含当前设备" in reasons and "即将过期" in reasons and "无有效代码签名身份" in reasons
    # 无描述文件
    info5 = _base_info()
    info5["wda_profile"] = None
    assert verdicts(info5)["signing"]["verdict"] == "ACTION_REQUIRED"
    # HID 有硬件
    info6 = _base_info()
    info6["hid_hardware"] = {"hardware_detected": True, "matches": ["ESP32"]}
    assert verdicts(info6)["hid"]["verdict"].startswith("HARDWARE_PRESENT")


def test_renew_command_and_render_md():
    cmd = renew_command("UDID", "ABCDE12345", bundle_id="com.example.wda")
    joined = " ".join(cmd)
    assert "WebDriverAgentRunner" in joined and "DEVELOPMENT_TEAM=ABCDE12345" in joined
    assert "PRODUCT_BUNDLE_IDENTIFIER=com.example.wda" in joined and "USE_PORT=8100" in joined
    assert cmd[-1] == "test-without-building"
    md = render_md({"generated_at": "now", "device": {"name": "iPhone", "identifier": "CORE", "transport": "wired", "state": "connected"},
                    "wda": {"url": "http://127.0.0.1:18110", "reachable": True, "ready": True, "ip": "10.0.0.5"},
                    "network": {"host_ip": "10.0.0.2", "device_ip": "10.0.0.5", "same_host_ip": True,
                                "wda_port": 8100, "wda_port_reachable": False, "wda_port_reason": "timeout",
                                "video_port": 9100, "video_port_reachable": False, "video_port_reason": "timeout"},
                    "wda_profile": None, "identities": [], "hid_hardware": {"hardware_detected": False},
                    "verdicts": verdicts(_base_info())})
    assert "Spike 诊断报告" in md and "USB 路线" in md and "脱机路线 A" in md
