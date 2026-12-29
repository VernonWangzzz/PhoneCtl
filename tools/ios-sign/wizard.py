#!/usr/bin/env python3
"""iOS 签名/脱机/HID 技术 spike 诊断工具（M19 前置向导）。

子命令：
  doctor   一次性采集：设备连接(Wired/网络)、WDA 状态、LAN 8100 可达性、已装 WDA、内嵌描述文件到期、
           签名身份、HID USB 硬件探测，并给出 USB / 脱机路线A / 个人签名落地方案 / HID 的 go/no-go 判定
  profiles 列出本机 Xcode 描述文件（到期/团队/是否包含当前设备）
  certs    列出代码签名身份（SHA-1、团队 OU、有效期、状态）
  renew    打印/执行 WDA 重签命令（默认 dry-run；--yes 才真正执行 xcodebuild）

仅依赖 macOS 系统命令：xcrun devicectl、security、ideviceinfo(可选)、ioreg(可选)。
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import json
import os
import plistlib
import re
import socket
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path
from typing import Any

DEFAULT_UDID = "00008030-001A2B3C4D5E001E"
DEFAULT_WDA_URL = "http://127.0.0.1:18110"
DEFAULT_WDA_APP = "~/.local/share/iphone-use/derived_data/Build/Products/Debug-iphoneos/WebDriverAgentRunner-Runner.app"
DEFAULT_PROFILES_DIR = "~/Library/Developer/Xcode/UserData/Provisioning Profiles"


# ---------- 基础执行 ----------
def run(cmd: list[str], timeout: float = 20.0) -> tuple[int, str, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except FileNotFoundError:
        return 127, "", f"command not found: {cmd[0]}"
    except subprocess.TimeoutExpired:
        return 124, "", f"timeout: {' '.join(cmd[:3])}"
    except Exception as exc:  # noqa: BLE001
        return 1, "", f"{type(exc).__name__}: {exc}"


def _parse_dt(s: str | dt.datetime | None) -> dt.datetime | None:
    if isinstance(s, dt.datetime):
        d = s
    elif isinstance(s, str) and s.strip():
        txt = s.strip().replace(" CST", "").replace(" GMT", "")
        for fmt in ("%a %b %d %H:%M:%S %Y", "%b %d %H:%M:%S %Y", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d %H:%M:%S"):
            try:
                d = dt.datetime.strptime(txt, fmt)
                break
            except ValueError:
                d = None  # type: ignore[assignment]
        if d is None:
            try:
                d = dt.datetime.fromisoformat(s.strip().replace("Z", "+00:00"))
            except ValueError:
                return None
    else:
        return None
    if d.tzinfo is not None:
        d = d.astimezone().replace(tzinfo=None)
    return d


def days_left(exp: dt.datetime | str | None, now: dt.datetime | None = None) -> int | None:
    e = _parse_dt(exp)
    if e is None:
        return None
    n = now or dt.datetime.now()
    return int((e - n).total_seconds() // 86400)


# ---------- 解析器（纯函数，便于测试） ----------
def parse_identities(out: str) -> list[dict[str, Any]]:
    """解析 `security find-identity -v -p codesigning` 输出。"""
    res: list[dict[str, Any]] = []
    for line in out.splitlines():
        m = re.match(r'\s*\d+\)\s+([0-9A-Fa-f]{40})\s+"([^"]+)"(.*)$', line)
        if not m:
            continue
        sha1, name, rest = m.group(1).upper(), m.group(2), m.group(3).strip()
        status = "valid"
        if rest and "CSSMERR" in rest:
            status = "invalid"
        m_team = re.search(r"\(([A-Z0-9]{10})\)\"?\s*$", name)
        team = m_team.group(1) if m_team else ""
        res.append({"sha1": sha1, "name": name, "status": status, "team": team, "detail": rest})
    return res


def parse_cert_blocks(out: str) -> list[dict[str, Any]]:
    """解析 `security find-certificate -a -Z -p -c <cn>` 输出（SHA-1 + PEM 块）。"""
    blocks: list[dict[str, Any]] = []
    for chunk in re.split(r"(?=SHA-256 hash:)", out):
        m1 = re.search(r"SHA-1 hash:\s*([0-9A-Fa-f]{40})", chunk)
        pem = re.search(r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", chunk, re.S)
        if not m1 or not pem:
            continue
        blocks.append({"sha1": m1.group(1).upper(), "pem": pem.group(0)})
    return blocks


def cert_sha1_from_pem(pem: str) -> str:
    b64 = "".join(line.strip() for line in pem.splitlines() if not line.startswith("-----"))
    der = base64.b64decode(b64)
    return hashlib.sha1(der).hexdigest().upper()


def parse_profile_bytes(data: bytes) -> dict[str, Any]:
    """解析 mobileprovision plist 字节，返回摘要。"""
    p = plistlib.loads(data)
    ent = p.get("Entitlements") or {}
    exp = p.get("ExpirationDate")
    created = p.get("CreationDate")
    exp_dt = exp if isinstance(exp, dt.datetime) else None
    devs = p.get("ProvisionedDevices") or []
    return {
        "name": p.get("Name", ""),
        "uuid": p.get("UUID", ""),
        "team_id": (p.get("TeamIdentifier") or [""])[0] if isinstance(p.get("TeamIdentifier"), list) else str(p.get("TeamIdentifier") or ""),
        "app_id": ent.get("application-identifier", ""),
        "get_task_allow": bool(ent.get("get-task-allow")),
        "expires_at": exp_dt.isoformat(timespec="seconds") if exp_dt else str(exp or ""),
        "created_at": created.isoformat(timespec="seconds") if isinstance(created, dt.datetime) else str(created or ""),
        "expires_in_days": days_left(exp_dt),
        "provisions_all_devices": bool(p.get("ProvisionsAllDevices")),
        "provisioned_devices": list(devs),
        "device_count": len(devs),
    }


def decode_profile(path: str | Path) -> dict[str, Any] | None:
    rc, out, _ = run(["security", "cms", "-D", "-i", str(path)], timeout=10)
    if rc != 0 or not out:
        return None
    try:
        prof = parse_profile_bytes(out.encode("latin-1"))
    except Exception:  # noqa: BLE001
        return None
    prof["path"] = str(path)
    return prof


def list_profiles(directory: str | Path | None = None) -> list[dict[str, Any]]:
    d = Path(os.path.expanduser(str(directory or DEFAULT_PROFILES_DIR)))
    if not d.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for f in sorted(d.glob("*.mobileprovision")):
        prof = decode_profile(f)
        if prof:
            out.append(prof)
    return out


def parse_devices_json(data: dict[str, Any]) -> list[dict[str, Any]]:
    devices = (data.get("result") or {}).get("devices") or []
    out: list[dict[str, Any]] = []
    for d in devices:
        props = d.get("properties") or {}
        hw = props.get("hardware") or d.get("hardwareProperties") or {}
        conn = props.get("connection") or d.get("connectionProperties") or {}
        sw = props.get("software") or {}
        dp = d.get("deviceProperties") or {}
        out.append({
            "identifier": d.get("identifier") or d.get("udid") or "",
            "udid": hw.get("udid") or dp.get("udid") or "",
            "name": (dp.get("name") or hw.get("name") or d.get("name") or ""),
            "model": hw.get("marketingName") or hw.get("deviceName") or "",
            "product_type": hw.get("productType") or "",
            "platform": hw.get("platform") or "",
            "reality": hw.get("reality") or "",
            "transport": conn.get("transportType") or "",
            "state": conn.get("state") or props.get("state") or d.get("state") or "",
            "pairing": conn.get("pairingState") or "",
            "tunnel_ip": conn.get("tunnelIPAddressString") or conn.get("tunnelIPAddress") or "",
            "os_version": dp.get("osVersionNumber") or sw.get("osVersion") or "",
        })
    return out


def parse_apps_json(data: dict[str, Any]) -> list[dict[str, Any]]:
    apps = (data.get("result") or {}).get("apps") or []
    return [{"name": a.get("name", ""), "bundle_id": a.get("bundleIdentifier", ""), "version": a.get("version", "")}
            for a in apps]


def tcp_probe(host: str, port: int, timeout: float = 2.0) -> tuple[bool, str]:
    if not host:
        return False, "no_host"
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True, "open"
    except socket.timeout:
        return False, "timeout"
    except ConnectionRefusedError:
        return False, "refused"
    except OSError as exc:
        return False, f"{type(exc).__name__}: {exc}"


def wda_status(url: str, timeout: float = 3.0) -> dict[str, Any] | None:
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/status", timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
        v = data.get("value") or {}
        return {
            "reachable": True,
            "ready": bool(v.get("ready")),
            "state": v.get("state") or v.get("message") or "",
            "build_version": (v.get("build") or {}).get("version", ""),
            "os_version": (v.get("os") or {}).get("version", ""),
            "ip": (v.get("ios") or {}).get("ip", ""),
            "raw_message": v.get("message", ""),
        }
    except Exception as exc:  # noqa: BLE001
        return {"reachable": False, "error": f"{type(exc).__name__}: {exc}", "ip": ""}


def parse_ideviceinfo(out: str) -> dict[str, str]:
    res: dict[str, str] = {}
    for line in out.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            res[k.strip()] = v.strip()
    return res


def usb_hid_hint(ioreg_out: str) -> dict[str, Any]:
    """从 ioreg 文本判断是否可能插着 ESP32 / HID 开发板。"""
    keywords = ["ESP32", "Espressif", "USB JTAG/serial debug unit", "CH340", "CP210"]
    found = [k for k in keywords if k.lower() in ioreg_out.lower()]
    return {"hardware_detected": bool(found), "matches": found}


# ---------- doctor ----------
def _host_ip() -> str:
    for iface in ("en0", "en1"):
        rc, out, _ = run(["ipconfig", "getifaddr", iface], timeout=5)
        if rc == 0 and out.strip():
            return out.strip()
    return ""


def _temp_json(cmd_prefix: list[str], subcmd: list[str], timeout: float = 15.0) -> dict[str, Any] | None:
    with tempfile.TemporaryDirectory(prefix="ios-spike-") as td:
        path = Path(td) / "out.json"
        rc, _, _ = run(cmd_prefix + subcmd + ["--json-output", str(path)], timeout=timeout)
        if rc == 0 and path.exists():
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                return None
    return None


def verdicts(info: dict[str, Any]) -> dict[str, Any]:
    """根据采集结果给出 go/no-go。纯函数。"""
    wda = info.get("wda") or {}
    dev = info.get("device") or {}
    prof = info.get("wda_profile") or {}
    net = info.get("network") or {}
    hid = info.get("hid_hardware") or {}
    certs = info.get("identities") or []
    valid_certs = [c for c in certs if c.get("status") == "valid"]

    usb_ok = bool(dev.get("transport") == "wired" and dev.get("state") == "connected" and wda.get("reachable"))
    lan_ok = bool(net.get("wda_port_reachable"))
    offline_reason = []
    if not usb_ok:
        offline_reason.append("USB 连接或 WDA 未就绪")
    if not lan_ok:
        offline_reason.append(f"设备局域网 {net.get('device_ip') or '?'}:{net.get('wda_port', 8100)} 不可达（{net.get('wda_port_reason', 'unknown')}），当前 WDA 仅能通过本机 usbmux 转发访问")
    offline = "NO-GO（当前条件）" if not (usb_ok and lan_ok) else "PARTIAL（LAN 可达，需拔 USB 验证保活/重连）"
    if info.get("offline_unplug_tested") and usb_ok and lan_ok:
        offline = "GO"
    if usb_ok and lan_ok:
        offline_reason.append("尚未拔 USB 验证后台保活与重连")

    exp = prof.get("expires_in_days")
    sign_reason = []
    if not prof:
        sign_reason.append("未找到 WDA 内嵌描述文件")
    else:
        if not prof.get("device_included"):
            sign_reason.append("WDA 描述文件未包含当前设备")
        if exp is not None and exp <= 0:
            sign_reason.append("WDA 描述文件已过期")
        elif exp is not None and exp <= 8:
            sign_reason.append(f"WDA 描述文件即将过期（剩 {exp} 天），需自动重签")
    if not valid_certs:
        sign_reason.append("无有效代码签名身份")
    signing = "GO" if not sign_reason else "ACTION_REQUIRED"

    hid_v = "BLOCKED（未检测到 ESP32/USB 串口 HID 硬件）" if not hid.get("hardware_detected") else "HARDWARE_PRESENT（固件/配对未验证）"
    return {
        "usb_route": "GO" if usb_ok else "NO-GO",
        "offline_route_a": {"verdict": offline, "reasons": offline_reason},
        "signing": {"verdict": signing, "reasons": sign_reason,
                    "profile_expires_in_days": exp, "valid_identities": len(valid_certs)},
        "hid": {"verdict": hid_v, "hardware_detected": bool(hid.get("hardware_detected")),
                "matches": hid.get("matches", [])},
    }


def doctor(udid: str | None = None, wda_url: str = DEFAULT_WDA_URL, wda_app: str = DEFAULT_WDA_APP,
           wda_port: int = 8100, video_port: int = 9100, profiles_dir: str | None = None,
           timeout: float = 2.0, skip_hid: bool = False) -> dict[str, Any]:
    # 1) 设备
    dev_json = _temp_json(["xcrun", "devicectl"], ["list", "devices"]) or {}
    devices = parse_devices_json(dev_json)
    physical = [d for d in devices if d.get("reality") == "physical"]
    dev = None
    if udid:
        dev = next((d for d in physical if d["udid"] == udid or d["identifier"] == udid), None)
    if dev is None:
        dev = next((d for d in physical if d.get("state") == "connected" and d.get("transport") == "wired"), None)
    if dev is None:
        dev = next((d for d in physical if d.get("state") == "connected"), None)
    target_udid = (dev or {}).get("udid") or (dev or {}).get("identifier") or udid or DEFAULT_UDID

    # 2) ideviceinfo 补充
    info: dict[str, str] = {}
    rc, out, _ = run(["ideviceinfo", "-u", target_udid], timeout=10)
    if rc == 0 and out:
        raw = parse_ideviceinfo(out)
        for k in ("ProductVersion", "ProductType", "DeviceName", "ActivationState"):
            if k in raw:
                info[k] = raw[k]
    if dev and "ProductVersion" in info:
        dev["os_version"] = info["ProductVersion"]

    # 3) WDA 状态与 LAN 端口
    wda = wda_status(wda_url) or {"reachable": False, "ip": ""}
    device_ip = (wda.get("ip") or "").strip()
    host_ip = _host_ip()
    lan_reach, lan_reason = (False, "no_ip")
    video_reach, video_reason = (False, "no_ip")
    if device_ip:
        lan_reach, lan_reason = tcp_probe(device_ip, wda_port, timeout=timeout)
        video_reach, video_reason = tcp_probe(device_ip, video_port, timeout=min(timeout, 1.5))

    # 4) 已安装 app（是否装了 WDA）
    apps: list[dict[str, Any]] = []
    if dev:
        aj = _temp_json(["xcrun", "devicectl", "device", "info", "apps", "--device", target_udid], [])
        if aj:
            apps = parse_apps_json(aj)
    wda_apps = [a for a in apps if "webdriver" in a["name"].lower() or "wda" in a["bundle_id"].lower()]

    # 5) WDA 内嵌描述文件
    app_path = Path(os.path.expanduser(wda_app))
    prov_path = app_path / "embedded.mobileprovision" if app_path.suffix != ".mobileprovision" else app_path
    prof = decode_profile(prov_path) if prov_path.exists() else None
    if prof is not None:
        prof["device_included"] = target_udid in (prof.get("provisioned_devices") or [])

    # 6) 签名身份
    rc, out, _ = run(["security", "find-identity", "-v", "-p", "codesigning"], timeout=10)
    identities = parse_identities(out) if rc == 0 else []
    for c in identities:
        if c["status"] != "valid":
            continue
        rc2, cert_out, _ = run(["security", "find-certificate", "-a", "-Z", "-p", "-c", c["name"]], timeout=10)
        if rc2 == 0:
            for b in parse_cert_blocks(cert_out):
                if b["sha1"] == c["sha1"]:
                    # 用临时文件交给 openssl 解析有效期（避免 shell 管道）
                    with tempfile.NamedTemporaryFile("w", suffix=".pem", delete=False) as tf:
                        tf.write(b["pem"])
                        pem_path = tf.name
                    try:
                        rc4, dout, _ = run(["openssl", "x509", "-in", pem_path, "-noout", "-enddate", "-startdate"], timeout=10)
                    finally:
                        try:
                            os.unlink(pem_path)
                        except OSError:
                            pass
                    if rc4 == 0:
                        kv = parse_ideviceinfo(dout)  # KEY=VALUE
                        c["not_before"] = kv.get("notBefore", "")
                        c["not_after"] = kv.get("notAfter", "")
                        c["expires_in_days"] = days_left(c["not_after"])
                    break

    # 7) HID 硬件探测
    hid = {"hardware_detected": False, "matches": []}
    if not skip_hid:
        rc, out, _ = run(["ioreg", "-p", "IOUSB", "-l", "-w0"], timeout=8)
        if rc == 0:
            hid = usb_hid_hint(out)

    # 8) 描述文件列表概要（仅当前设备匹配的）
    profs = list_profiles(profiles_dir) if profiles_dir else []
    # 默认目录读取按需由 profiles 子命令完成；doctor 若未指定目录不扫描全量（避免慢）
    data: dict[str, Any] = {
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "device": dev or {"identifier": target_udid, "state": "unknown"},
        "idevice": info,
        "wda": {**wda, "url": wda_url, "local_forwarded": bool(wda.get("reachable"))},
        "network": {"host_ip": host_ip, "device_ip": device_ip, "wda_port": wda_port,
                    "wda_port_reachable": lan_reach, "wda_port_reason": lan_reason,
                    "video_port": video_port, "video_port_reachable": video_reach,
                    "video_port_reason": video_reason,
                    "same_host_ip": bool(host_ip and device_ip and host_ip.rsplit(".", 1)[0] == device_ip.rsplit(".", 1)[0])},
        "apps": {"total": len(apps), "wda_installed": wda_apps, "all_names": [a["name"] for a in apps][:30]},
        "wda_profile": prof,
        "identities": identities,
        "hid_hardware": hid,
        "profiles_scanned": len(profs),
    }
    data["verdicts"] = verdicts(data)
    return data


def render_md(info: dict[str, Any]) -> str:
    d = info.get("device") or {}
    w = info.get("wda") or {}
    n = info.get("network") or {}
    p = info.get("wda_profile") or {}
    v = info.get("verdicts") or {}
    hid = info.get("hid_hardware") or {}
    lines = [
        "# iOS 脱机/签名/HID Spike 诊断报告", "",
        f"- 生成时间：{info.get('generated_at')}",
        f"- 设备：{d.get('name', '')} UDID `{d.get('udid', '')}`（coredevice `{d.get('identifier', '')}`）"
        f"{d.get('model', '')} {d.get('product_type', '')} iOS {info.get('idevice', {}).get('ProductVersion') or d.get('os_version', '')}",
        f"- 当前连接：{d.get('transport', '')} / {d.get('state', '')} / pairing={d.get('pairing', '')}",
        f"- WDA（本机转发）：{w.get('url')} reachable={w.get('reachable')} ready={w.get('ready')} "
        f"version={w.get('build_version', '')} device_ip={w.get('ip', '')}",
        f"- 网络：host_ip={n.get('host_ip', '')} device_ip={n.get('device_ip', '')} same_subnet={n.get('same_host_ip')}",
        f"- 设备 LAN 端口：{n.get('wda_port')} {'OPEN' if n.get('wda_port_reachable') else 'CLOSED/TIMEOUT'} "
        f"({n.get('wda_port_reason')})；{n.get('video_port')} {'OPEN' if n.get('video_port_reachable') else 'CLOSED/TIMEOUT'} ({n.get('video_port_reason')})",
        f"- WDA 已安装：{', '.join(a['name'] + ' (' + a['bundle_id'] + ')' for a in (info.get('apps') or {}).get('wda_installed', [])) or '否'}",
    ]
    if p:
        lines.append(f"- WDA 描述文件：{p.get('name')} team={p.get('team_id')} app_id={p.get('app_id')} "
                     f"到期 {p.get('expires_at')}（剩 {p.get('expires_in_days')} 天）设备包含={p.get('device_included')} "
                     f"get-task-allow={p.get('get_task_allow')} 设备数={p.get('device_count')}")
    else:
        lines.append("- WDA 描述文件：未找到")
    ids = info.get("identities") or []
    lines.append(f"- 签名身份：{sum(1 for c in ids if c.get('status') == 'valid')}/{len(ids)} 有效")
    for c in ids:
        lines.append(f"  - {c.get('status')} {c.get('name')} 团队={c.get('team')} "
                     f"到期={c.get('not_after', '?')}（剩 {c.get('expires_in_days', '?')} 天）")
    lines.append(f"- HID 硬件：detected={hid.get('hardware_detected')} matches={hid.get('matches')}")
    lines += ["", "## 判定", "",
              f"- USB 路线：**{v.get('usb_route')}**",
              f"- 脱机路线 A：**{(v.get('offline_route_a') or {}).get('verdict')}** — {'；'.join((v.get('offline_route_a') or {}).get('reasons', []))}",
              f"- 签名/重签：**{(v.get('signing') or {}).get('verdict')}** — {'；'.join((v.get('signing') or {}).get('reasons', [])) or '描述文件有效且包含当前设备'}",
              f"- HID：**{(v.get('hid') or {}).get('verdict')}**"]
    return "\n".join(lines) + "\n"


def renew_command(udid: str, team: str, bundle_id: str = "com.example.phonectl.wda",
                  project: str = "~/.local/share/iphone-use/runtime/WebDriverAgent/WebDriverAgent.xcodeproj",
                  derived: str = "~/.local/share/iphone-use/derived_data") -> list[str]:
    return [
        "xcodebuild", "-project", os.path.expanduser(project), "-scheme", "WebDriverAgentRunner",
        "-configuration", "Debug", "-destination", f"id={udid}",
        "-derivedDataPath", os.path.expanduser(derived), "-allowProvisioningUpdates",
        f"DEVELOPMENT_TEAM={team}", "CODE_SIGN_STYLE=Automatic", "CODE_SIGN_IDENTITY=Apple Development",
        f"PRODUCT_BUNDLE_IDENTIFIER={bundle_id}", "USE_PORT=8100", "test-without-building",
    ]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="iOS 签名/脱机/HID spike 诊断向导")
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("doctor")
    d.add_argument("--udid", default=None)
    d.add_argument("--wda-url", default=DEFAULT_WDA_URL)
    d.add_argument("--wda-app", default=DEFAULT_WDA_APP)
    d.add_argument("--profiles-dir", default=None)
    d.add_argument("--timeout", type=float, default=2.0)
    d.add_argument("--skip-hid", action="store_true")
    d.add_argument("--json", action="store_true")
    d.add_argument("--out", default=None, help="写出报告文件（.json 或 .md）")
    p = sub.add_parser("profiles")
    p.add_argument("--dir", default=None)
    p.add_argument("--udid", default=None)
    p.add_argument("--json", action="store_true")
    c = sub.add_parser("certs")
    c.add_argument("--json", action="store_true")
    r = sub.add_parser("renew")
    r.add_argument("--udid", default=DEFAULT_UDID)
    r.add_argument("--team", required=True)
    r.add_argument("--bundle-id", default="com.example.phonectl.wda")
    r.add_argument("--yes", action="store_true", help="真正执行 xcodebuild（否则只打印命令）")
    args = ap.parse_args(argv)

    if args.cmd == "doctor":
        info = doctor(udid=args.udid, wda_url=args.wda_url, wda_app=args.wda_app,
                      profiles_dir=args.profiles_dir, timeout=args.timeout, skip_hid=args.skip_hid)
        if args.out:
            outp = Path(args.out)
            outp.write_text(json.dumps(info, ensure_ascii=False, indent=2) if outp.suffix == ".json" else render_md(info),
                            encoding="utf-8")
        if args.json:
            print(json.dumps(info, ensure_ascii=False, indent=2))
        else:
            print(render_md(info), end="")
        v = info["verdicts"]
        # 退出码：USB ✅ 且离线/签名无阻塞才返回 0；否则 2（诊断工具仍打印报告）
        ok = v["usb_route"] == "GO" and v["signing"]["verdict"] == "GO"
        return 0 if ok else 2
    if args.cmd == "profiles":
        profs = list_profiles(args.dir)
        if args.udid:
            for x in profs:
                x["device_included"] = args.udid in (x.get("provisioned_devices") or [])
        if args.json:
            print(json.dumps(profs, ensure_ascii=False, indent=2))
        else:
            for x in sorted(profs, key=lambda z: int(z["expires_in_days"]) if isinstance(z.get("expires_in_days"), int) else 99999):
                print(f"{x.get('expires_in_days')}d | team={x.get('team_id')} | {x.get('name')} | {x.get('app_id')} "
                      f"| devices={x.get('device_count')} | device_match={x.get('device_included', '?')}")
        return 0
    if args.cmd == "certs":
        rc, out, err = run(["security", "find-identity", "-v", "-p", "codesigning"], timeout=10)
        ids = parse_identities(out) if rc == 0 else []
        if args.json:
            print(json.dumps(ids, ensure_ascii=False, indent=2))
        else:
            for x in ids:
                print(f"{x['status']} | {x['team']} | {x['name']} | {x['sha1']}")
        return 0
    if args.cmd == "renew":
        cmd = renew_command(args.udid, args.team, bundle_id=args.bundle_id)
        print(" ".join(cmd))
        if not args.yes:
            print("(dry-run；加 --yes 执行，可能需要 Xcode 账号登录并会重启 WDA)")
            return 0
        rc, out, err = run(cmd, timeout=240)
        sys.stdout.write(out)
        sys.stderr.write(err)
        return rc
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
