#!/usr/bin/env python3
"""ESP32 HID 板卡协议模拟器（无硬件联调/CI 用）。

用法：
  python3 tools/hid-firmware-sim.py            # 创建 pty，打印 {"port": "/dev/ttys...", ...} 并服务
  python3 tools/hid-firmware-sim.py --stdio    # stdin/stdout JSON-line 模式（测试）
  python3 tools/hid-firmware-sim.py --log /tmp/hid-sim.log --latency-ms 50

协议：一行一个 JSON：
  host -> board: {"cmd":"status"} / {"cmd":"tap","x":100,"y":200} / {"cmd":"swipe",...}
                 {"cmd":"touch","action":"down|move|up","x":...} / {"cmd":"key","system":"home"}
                 {"cmd":"text","text":"..."} / {"cmd":"clipboard","op":"paste","text":"..."}
  board -> host: {"ok":true,...} 或 {"ok":false,"error":"..."}
"""
from __future__ import annotations

import argparse
import json
import os
import pty
import select
import sys
import termios
import time
import tty
from pathlib import Path

VALID_CMDS = {"status", "session", "config", "tap", "swipe", "touch", "key", "text", "clipboard",
              "move", "click"}

DEFAULT_STATE = {
    "mode": "ble", "pointer": "relative", "connected": True,
    "screen_w": 1170, "screen_h": 2532, "rotation": 0, "click_settle_ms": 0,
    "pos": [0, 0],
}


def handle(cmd: dict, *, log_path: Path | None, latency_ms: float,
           state: dict | None = None) -> dict:
    if not isinstance(cmd, dict):
        return {"ok": False, "error": "not_object"}
    if latency_ms > 0:
        time.sleep(latency_ms / 1000.0)
    name = str(cmd.get("cmd") or "")
    if log_path is not None:
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(cmd, ensure_ascii=False) + "\n")
        except OSError:
            pass
    if state is None:
        state = dict(DEFAULT_STATE)
    if name == "status":
        return {"ok": True, "firmware": "sim", "version": "0.2", "transport": "pty-stdio-sim",
                "mode": state["mode"], "pointer": state["pointer"],
                "connected": state["connected"], "screen_w": state["screen_w"],
                "screen_h": state["screen_h"], "rotation": state["rotation"]}
    if name == "config":
        for k in ("screen_w", "screen_h"):
            if k in cmd:
                v = cmd[k]
                if isinstance(v, bool) or not isinstance(v, int) or v <= 0:
                    return {"ok": False, "error": f"bad_{k}"}
                state[k] = v
        if "rotation" in cmd:
            v = cmd["rotation"]
            if isinstance(v, bool) or not isinstance(v, int) or v not in (0, 90, 180, 270):
                return {"ok": False, "error": "bad_rotation"}
            state["rotation"] = v
        if "pointer" in cmd:
            v = str(cmd["pointer"]).lower()
            if v not in ("relative", "absolute"):
                return {"ok": False, "error": "bad_pointer"}
            state["pointer"] = v
        if "click_settle_ms" in cmd:
            v = cmd["click_settle_ms"]
            if isinstance(v, bool) or not isinstance(v, int) or v < 0:
                return {"ok": False, "error": "bad_click_settle_ms"}
            state["click_settle_ms"] = v
        return {"ok": True, "config": {k: state.get(k) for k in DEFAULT_STATE}}
    if name == "move":
        dx, dy = cmd.get("dx"), cmd.get("dy")
        if isinstance(dx, bool) or isinstance(dy, bool) or not isinstance(dx, int) or not isinstance(dy, int):
            return {"ok": False, "error": "bad_dx_dy"}
        pos = state.get("pos") or [0, 0]
        pos = [max(0, min(state["screen_w"] - 1, pos[0] + dx)),
               max(0, min(state["screen_h"] - 1, pos[1] + dy))]
        state["pos"] = pos
        return {"ok": True, "pos": list(pos)}
    if name == "click":
        return {"ok": True, "pos": list(state.get("pos") or [0, 0])}
    if name not in VALID_CMDS:
        return {"ok": False, "error": f"unknown_cmd: {name}"}
    if name in ("tap", "touch", "swipe"):
        for key in ("x", "y"):
            if name != "swipe" and key in cmd and not isinstance(cmd[key], int):
                return {"ok": False, "error": f"bad_{key}"}
        if name == "swipe":
            for key in ("x1", "y1", "x2", "y2"):
                if key in cmd and not isinstance(cmd[key], int):
                    return {"ok": False, "error": f"bad_{key}"}
    return {"ok": True}


def serve_stdio(log_path: Path | None, latency_ms: float, state: dict | None = None) -> int:
    state = dict(state or DEFAULT_STATE)
    for line in sys.stdin:
        text = line.strip()
        if not text:
            continue
        try:
            cmd = json.loads(text)
        except Exception as exc:  # noqa: BLE001
            resp = {"ok": False, "error": f"bad_json: {exc}"}
        else:
            resp = handle(cmd, log_path=log_path, latency_ms=latency_ms, state=state)
        print(json.dumps(resp, ensure_ascii=False), flush=True)
    return 0


def serve_pty(log_path: Path | None, latency_ms: float, state: dict | None = None) -> int:
    state = dict(state or DEFAULT_STATE)
    master, slave = pty.openpty()
    tty.setraw(slave)
    tty.setraw(master)
    port = os.ttyname(slave)
    print(json.dumps({"ok": True, "port": port, "firmware": "sim"}, ensure_ascii=False), flush=True)
    buf = b""
    try:
        while True:
            ready, _, _ = select.select([master], [], [], 0.5)
            if not ready:
                continue
            try:
                chunk = os.read(master, 4096)
            except OSError:
                break
            if not chunk:
                break
            buf += chunk
            while b"\n" in buf:
                raw, buf = buf.split(b"\n", 1)
                text = raw.decode("utf-8", "replace").strip()
                if not text:
                    continue
                try:
                    cmd = json.loads(text)
                except Exception as exc:  # noqa: BLE001
                    resp = {"ok": False, "error": f"bad_json: {exc}"}
                else:
                    resp = handle(cmd, log_path=log_path, latency_ms=latency_ms, state=state)
                os.write(master, (json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
    except KeyboardInterrupt:
        pass
    finally:
        for fd in (master, slave):
            try:
                os.close(fd)
            except OSError:
                pass
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="ESP32 HID 协议模拟器（无硬件联调）")
    ap.add_argument("--stdio", action="store_true", help="stdin/stdout JSON-line 模式")
    ap.add_argument("--log", default=None, help="记录收到的命令 JSON 行")
    ap.add_argument("--latency-ms", type=float, default=0.0)
    ap.add_argument("--mode", default="ble", choices=["ble", "otg", "coredevice", "wincenter"])
    ap.add_argument("--pointer", default="relative", choices=["relative", "absolute"])
    args = ap.parse_args()
    log_path = Path(args.log).expanduser() if args.log else None
    state = dict(DEFAULT_STATE, mode=args.mode, pointer=args.pointer)
    return (serve_stdio(log_path, args.latency_ms, state) if args.stdio
            else serve_pty(log_path, args.latency_ms, state))


if __name__ == "__main__":
    raise SystemExit(main())
