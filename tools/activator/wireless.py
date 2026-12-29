#!/usr/bin/env python3
"""激活器：Android 无线 ADB（经典 tcpip 模式 + Android 11+ 配对）。

示例：
  python3 tools/activator/wireless.py status
  python3 tools/activator/wireless.py ip R5CX00FAKE01
  python3 tools/activator/wireless.py enable R5CX00FAKE01 --port 5555
  python3 tools/activator/wireless.py disable --usb
  python3 tools/activator/wireless.py pair 192.168.1.23:37000 123456

说明：
- enable = 读取手机 wlan0 IP → `adb -s SERIAL tcpip 5555`（重启 adbd 进入 TCP 监听）→ `adb connect IP:5555` → 校验在线；
- 切换 adbd 会清掉 `adb reverse`，如控制面依赖 reverse，切换后记得重新 `adb reverse tcp:8840 tcp:8840`（Agent 会自动重连）；
- disable --usb = `adb -s WIRELESS usb`（切回 USB 监听）+ `adb disconnect`；
- pair 用于 Android 11+ 无线调试配对码（开发者选项 → 无线调试 → 使用配对码配对），端口是系统弹窗里的配对端口（不是调试端口）。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from typing import Any

ADB = os.environ.get("ADB", "adb")
IP_RE = re.compile(r"inet\s+(\d{1,3}(?:\.\d{1,3}){3})/\d+")


def adb(*args: str, timeout: float = 20.0) -> tuple[int, str]:
    try:
        r = subprocess.run([ADB, *args], capture_output=True, text=True, timeout=timeout)
        return r.returncode, ((r.stdout or "") + (r.stderr or "")).strip()
    except FileNotFoundError:
        raise SystemExit(f"✘ 找不到 adb（{ADB}）；请安装 Android platform-tools 或设置 ADB 环境变量")
    except subprocess.TimeoutExpired:
        return 124, f"timeout after {timeout}s"


def parse_devices(output: str) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for line in output.splitlines():
        line = line.strip()
        if not line or line.startswith("List of devices") or line.startswith("*"):
            continue
        parts = line.split()
        if len(parts) >= 2:
            out.append({"serial": parts[0], "state": parts[1]})
    return out


def list_devices() -> list[dict[str, str]]:
    code, out = adb("devices")
    if code != 0:
        raise SystemExit(f"✘ adb devices 失败: {out}")
    return parse_devices(out)


def get_wlan_ip(serial: str) -> str | None:
    code, out = adb("-s", serial, "shell", "ip", "addr", "show", "wlan0")
    if code == 0:
        m = IP_RE.search(out)
        if m:
            return m.group(1)
    # 兼容个别 ROM 的字段名
    code, out = adb("-s", serial, "shell", "ip", "-f", "inet", "addr", "show", "wlan0")
    if code == 0:
        m = IP_RE.search(out)
        if m:
            return m.group(1)
    return None


def enable(serial: str, port: int = 5555, wait_s: float = 2.0) -> dict[str, Any]:
    ip = get_wlan_ip(serial)
    if not ip:
        raise SystemExit(f"✘ 读取 {serial} 的 wlan0 IP 失败（请确认手机已连 Wi-Fi）")
    code, out = adb("-s", serial, "tcpip", str(port))
    if code != 0:
        raise SystemExit(f"✘ adb tcpip {port} 失败: {out}")
    time.sleep(max(0.3, wait_s))
    target = f"{ip}:{port}"
    code, out = adb("connect", target, timeout=15)
    if code != 0 or "connected" not in out.lower():
        hint = ""
        if "authenticate" in out.lower() or "unauthorized" in out.lower():
            hint = ("\n  手机端弹出了「允许 USB 调试吗？」授权框：请勾选「始终允许」并点「允许」后重试；"
                    "部分 Samsung 机型每次 `adb tcpip` 重启 adbd 都会要求确认，未授权时 USB/无线均显示 unauthorized。"
                    "\n  也可在手机 开发者选项 → 无线调试 里用本工具 `pair HOST:PORT CODE` 配对后走 Android 11+ 无线调试端口。")
        raise SystemExit(f"✘ adb connect {target} 失败: {out}{hint}")
    time.sleep(0.4)
    devices = list_devices()
    online = any(d["serial"] == target and d["state"] == "device" for d in devices)
    if not online:
        raise SystemExit(f"✘ {target} 未出现在 adb devices: {devices}")
    return {"serial": serial, "ip": ip, "port": port, "wireless": target, "connected": True}


def pair(host_port: str, code: str) -> dict[str, Any]:
    rc, out = adb("pair", host_port, code, timeout=25)
    ok = rc == 0 and "successfully paired" in out.lower()
    return {"host_port": host_port, "ok": ok, "output": out}


def disable(target: str | None = None, restore_usb: bool = False) -> dict[str, Any]:
    devices = list_devices()
    targets: list[str]
    if target:
        targets = [target]
    else:
        targets = [d["serial"] for d in devices
                   if ":" in d["serial"] and not d["serial"].startswith("emulator")]
    done: list[str] = []
    for t in targets:
        if restore_usb:
            adb("-s", t, "usb")
            time.sleep(0.4)
        adb("disconnect", t)
        done.append(t)
    return {"disconnected": done, "restore_usb": restore_usb}


def main() -> int:
    ap = argparse.ArgumentParser(description="Android 无线 ADB 激活器（tcpip / 配对）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("status", help="列出 adb 设备（USB/无线）")
    sp.add_argument("--json", action="store_true")
    sp = sub.add_parser("ip", help="读取设备 wlan0 IP")
    sp.add_argument("serial")
    sp = sub.add_parser("enable", help="开启经典无线 ADB（tcpip + connect）")
    sp.add_argument("serial")
    sp.add_argument("--port", type=int, default=5555)
    sp.add_argument("--wait", type=float, default=2.0, help="tcpip 重启 adbd 等待秒数")
    sp.add_argument("--json", action="store_true")
    sp = sub.add_parser("disable", help="断开无线 ADB（可切回 USB）")
    sp.add_argument("--target", default=None, help="指定 IP:PORT（默认断开所有无线设备）")
    sp.add_argument("--usb", action="store_true", help="同时发送 adb usb 切回 USB 监听")
    sp.add_argument("--json", action="store_true")
    sp = sub.add_parser("pair", help="Android 11+ 无线调试配对（host:port + 6 位配对码）")
    sp.add_argument("host_port")
    sp.add_argument("code")
    sp.add_argument("--json", action="store_true")
    args = ap.parse_args()

    if args.cmd == "status":
        devs = list_devices()
        if args.json:
            print(json.dumps(devs, ensure_ascii=False))
        else:
            for d in devs:
                kind = "wireless" if ":" in d["serial"] else "usb"
                print(f"{d['serial']}\t{d['state']}\t{kind}")
        return 0
    if args.cmd == "ip":
        ip = get_wlan_ip(args.serial)
        if not ip:
            print(f"✘ 读取 {args.serial} IP 失败", file=sys.stderr)
            return 1
        print(ip)
        return 0
    if args.cmd == "enable":
        res = enable(args.serial, args.port, args.wait)
        if args.json:
            print(json.dumps(res, ensure_ascii=False))
        else:
            print(f"✔ 无线 ADB 已连接: {res['wireless']}（原 USB 序列号 {res['serial']}）")
            print(f"  提示：切换 adbd 会清除 adb reverse；需要时执行 adb -s {res['wireless']} reverse tcp:8840 tcp:8840")
        return 0
    if args.cmd == "disable":
        res = disable(args.target, args.usb)
        if args.json:
            print(json.dumps(res, ensure_ascii=False))
        else:
            if res["disconnected"]:
                print("✔ 已断开: " + ", ".join(res["disconnected"]) + ("（已切回 USB）" if res["restore_usb"] else ""))
            else:
                print("（没有无线 ADB 设备需要断开）")
        return 0
    if args.cmd == "pair":
        res = pair(args.host_port, args.code)
        if args.json:
            print(json.dumps(res, ensure_ascii=False))
        else:
            print(("✔ " if res["ok"] else "✘ ") + res["output"])
        return 0 if res["ok"] else 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
