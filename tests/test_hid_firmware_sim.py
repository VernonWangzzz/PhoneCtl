"""tests/test_hid_firmware_sim.py — 固件模拟协议（stdio 模式）与串口传输联调。"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SIM = ROOT / "tools" / "hid-firmware-sim.py"


def test_sim_stdio_protocol(tmp_path):
    p = subprocess.Popen([sys.executable, str(SIM), "--stdio", "--log", str(tmp_path / "cmd.jsonl")],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    assert p.stdin and p.stdout
    def rpc(obj):
        p.stdin.write(json.dumps(obj) + "\n")
        p.stdin.flush()
        return json.loads(p.stdout.readline())
    assert rpc({"cmd": "status"})["ok"] is True
    assert rpc({"cmd": "session", "op": "start"}) == {"ok": True}
    assert rpc({"cmd": "tap", "x": 10, "y": 20}) == {"ok": True}
    assert rpc({"cmd": "swipe", "x1": 1, "y1": 2, "x2": 3, "y2": 4, "ms": 100}) == {"ok": True}
    assert rpc({"cmd": "text", "text": "hi"}) == {"ok": True}
    assert rpc({"cmd": "clipboard", "op": "paste", "text": "你好"}) == {"ok": True}
    assert rpc({"cmd": "key", "system": "home"}) == {"ok": True}
    bad = rpc({"cmd": "tap", "x": "oops", "y": 1})
    assert bad["ok"] is False and "bad_x" in bad["error"]
    unk = rpc({"cmd": "explode"})
    assert unk["ok"] is False and "unknown_cmd" in unk["error"]
    p.stdin.close()
    assert p.wait(timeout=5) == 0
    lines = (tmp_path / "cmd.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 9 and json.loads(lines[0])["cmd"] == "status"


def test_transport_against_sim_pty(tmp_path):
    """真实 pty 起模拟器，SerialHidTransport 通过 pty 路径发命令（验证端到端串口读写）。"""
    from phonectl.devices.hid_transport import SerialHidTransport

    sim = subprocess.Popen([sys.executable, str(SIM)], stdout=subprocess.PIPE, text=True)
    try:
        assert sim.stdout
        hello = json.loads(sim.stdout.readline())
        port = hello["port"]

        # 不依赖 pyserial：用 os.open 的极简 serial 适配器
        class _PtySerial:
            def __init__(self, path, baud, timeout):
                self.fd = __import__("os").open(path, __import__("os").O_RDWR | __import__("os").O_NOCTTY)
                self.timeout = timeout
                self._buf = b""
                import tty
                tty.setraw(self.fd)

            def write(self, data):
                __import__("os").write(self.fd, data)

            def flush(self):
                pass

            def readline(self):
                import select, os, time
                deadline = time.monotonic() + (self.timeout or 1.0)
                while b"\n" not in self._buf:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        return b""
                    ready, _, _ = select.select([self.fd], [], [], left)
                    if not ready:
                        return b""
                    chunk = os.read(self.fd, 4096)
                    if not chunk:
                        return b""
                    self._buf += chunk
                line, self._buf = self._buf.split(b"\n", 1)
                return line + b"\n"

            def close(self):
                __import__("os").close(self.fd)

        tr = SerialHidTransport(port, default_timeout=2.0, serial_factory=_PtySerial)
        try:
            st = tr.status()
            assert st["ok"] is True and st["firmware"] == "sim"
            assert tr.call({"cmd": "tap", "x": 5, "y": 6}) == {"ok": True}
        finally:
            tr.close()
    finally:
        sim.terminate()
        try:
            sim.wait(timeout=5)
        except Exception:  # noqa: BLE001
            sim.kill()


def test_sim_config_and_status_mode_pointer(tmp_path):
    p = subprocess.Popen([sys.executable, str(SIM), "--stdio", "--mode", "otg", "--pointer", "absolute"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    assert p.stdin and p.stdout

    def rpc(obj):
        p.stdin.write(json.dumps(obj) + "\n")
        p.stdin.flush()
        return json.loads(p.stdout.readline())

    st = rpc({"cmd": "status"})
    assert st["ok"] is True and st["mode"] == "otg" and st["pointer"] == "absolute"
    assert st["connected"] is True and st["screen_w"] == 1170 and st["version"] == "0.2"
    cfg = rpc({"cmd": "config", "screen_w": 1000, "screen_h": 2000, "rotation": 90,
               "pointer": "relative", "click_settle_ms": 25})
    assert cfg["ok"] is True and cfg["config"]["screen_w"] == 1000
    st2 = rpc({"cmd": "status"})
    assert st2["screen_w"] == 1000 and st2["screen_h"] == 2000 and st2["rotation"] == 90
    assert st2["pointer"] == "relative"
    assert rpc({"cmd": "config", "screen_w": "bad"})["ok"] is False
    assert rpc({"cmd": "config", "rotation": 45})["ok"] is False
    assert rpc({"cmd": "config", "pointer": "wat"})["ok"] is False
    assert rpc({"cmd": "config", "click_settle_ms": -1})["ok"] is False
    p.stdin.close()
    assert p.wait(timeout=5) == 0
