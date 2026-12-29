#!/usr/bin/env python3
"""Electron 壳无人值守验收：挂载 dmg → 查 bundle 结构/签名/licenses → 边车自检 → 真启动 app（隐藏窗口）验端点与退出清理。

用法：
  python3 tools/electron-smoke.py --dmg dist/releases/v0.1.0/PhoneCtl-0.1.0.dmg --json
  python3 tools/electron-smoke.py --app /Applications/PhoneCtl.app
  python3 tools/electron-smoke.py --dmg … --no-launch     # 只查结构 + 边车，不启动 GUI
退出码：0 全通过；1 有检查失败；2 用法/环境问题。
"""
from __future__ import annotations

import argparse
import json
import os
import plistlib
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def http(method: str, url: str, token: str = "", timeout: float = 5.0) -> tuple[int, bytes]:
    req = urllib.request.Request(url, method=method)
    if token:
        req.add_header("X-PhoneCtl-Token", token)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception:  # noqa: BLE001
        return 0, b""


def port_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def run(cmd: list[str], timeout: float = 60, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)


def check_bundle(app: Path, out: dict) -> None:
    res = app / "Contents" / "Resources"
    exe = app / "Contents" / "MacOS" / "PhoneCtl"
    sidecar = res / "bin" / "phonectl"
    out["app_exe"] = exe.is_file() and os.access(exe, os.X_OK)
    out["app_asar"] = (res / "app.asar").is_file() or (res / "app" / "main.js").is_file()
    out["sidecar_exe"] = sidecar.is_file() and os.access(sidecar, os.X_OK)
    out["licenses_md"] = (res / "licenses" / "THIRD_PARTY_LICENSES.md").is_file()
    out["licenses_adb_notice"] = (res / "licenses" / "NOTICE.txt").is_file()
    out["licenses_ffmpeg_lgpl"] = (res / "licenses" / "COPYING.LGPLv2.1").is_file()
    try:
        info = plistlib.loads((app / "Contents" / "Info.plist").read_bytes())
        out["bundle_id"] = info.get("CFBundleIdentifier", "")
        out["bundle_version"] = info.get("CFBundleShortVersionString", "")
    except Exception:  # noqa: BLE001
        out["bundle_id"] = out["bundle_version"] = ""
    if not out["app_exe"]:
        out["errors"].append("缺少 Contents/MacOS/PhoneCtl")
    if not out["app_asar"]:
        out["errors"].append("缺少 Resources/app.asar（Electron 主进程）")
    if not out["sidecar_exe"]:
        out["errors"].append("缺少 Resources/bin/phonectl 边车")
    if out["bundle_id"] != "com.phonectl.desktop":
        out["errors"].append(f"CFBundleIdentifier 应为 com.phonectl.desktop，实际 {out['bundle_id']!r}")
    if not out["licenses_md"]:
        out["errors"].append("Resources/licenses/THIRD_PARTY_LICENSES.md 缺失")
    if shutil.which("codesign"):
        v = run(["codesign", "--verify", "--deep", "--strict", str(app)], 120)
        out["codesign_verify"] = v.returncode == 0
        if v.returncode != 0:
            out["errors"].append(f"codesign 校验失败: {v.stderr.strip()[:200]}")
        d = run(["codesign", "-dv", str(app)], 60)
        out["codesign_signature"] = "adhoc" if "Signature=adhoc" in d.stderr else ("other" if "Signature=" in d.stderr else "")


def check_sidecar_status(app: Path, out: dict, tmp: Path) -> None:
    sidecar = app / "Contents" / "Resources" / "bin" / "phonectl"
    data = tmp / "data-sidecar"
    data.mkdir(parents=True, exist_ok=True)
    env = {"HOME": str(Path.home()), "PATH": "/usr/bin:/bin", "PHONECTL_DATA": str(data),
           "PHONECTL_WDA_URL": "http://127.0.0.1:9"}
    r = run([str(sidecar), "client", "status", "--json"], timeout=60, env=env)
    try:
        d = json.loads(r.stdout or "{}")
    except Exception:  # noqa: BLE001
        d = {}
    by = {c.get("name"): c for c in d.get("checks", []) if isinstance(c, dict)}
    out["sidecar_status_ok"] = bool(d.get("ok"))
    out["sidecar_frozen"] = bool(d.get("frozen"))
    out["sidecar_bundled"] = {
        "adb": "内置" in str((by.get("android_adb") or {}).get("detail") or ""),
        "ffmpeg": "内置" in str((by.get("ffmpeg") or {}).get("detail") or ""),
        "scrcpy": bool((by.get("scrcpy_server") or {}).get("ok")),
        "node": "内置" in str((by.get("node") or {}).get("detail") or ""),
        "coredevice": "内置" in str((by.get("coredevice") or {}).get("detail") or ""),
        "vision_embedded": "内置" in str((by.get("vision") or {}).get("detail") or ""),
        "iphone_use": "内置" in str((by.get("iphone_use") or {}).get("detail") or ""),
    }
    for _k in ("node", "coredevice", "vision_embedded", "iphone_use"):
        if not out["sidecar_bundled"].get(_k):
            _name = {"vision_embedded": "vision", "coredevice": "coredevice",
                     "iphone_use": "iphone_use", "node": "node"}[_k]
            out["errors"].append(f"{_k} 未内置或未识别: {(by.get(_name) or {}).get('detail')!r}")

    # 内置 pymobiledevice3 代理可运行（`client pmd3 -- -h`）
    r3 = run([str(sidecar), "pmd3", "--", "--help"], timeout=60, env=env)
    out["sidecar_pmd3_help"] = r3.returncode == 0 and "pymobiledevice3" in (r3.stdout + r3.stderr)
    if not out["sidecar_pmd3_help"]:
        out["errors"].append(f"内置 pymobiledevice3 代理不可用: rc={r3.returncode} {(r3.stderr or r3.stdout)[:160]}")
    if not out["sidecar_status_ok"] or not out["sidecar_frozen"]:
        out["errors"].append(f"边车 client status 异常: ok={d.get('ok')} frozen={d.get('frozen')}")

    r2 = run([str(sidecar), "client", "doctor", "--json"], timeout=60, env=env)
    try:
        d2 = json.loads(r2.stdout or "{}")
    except Exception:  # noqa: BLE001
        d2 = {}
    out["sidecar_doctor_ok"] = bool(d2.get("ok")) and r2.returncode == 0
    if not out["sidecar_doctor_ok"]:
        out["errors"].append(f"边车 client doctor 失败: rc={r2.returncode} out={(r2.stdout or '')[:160]}")


def check_launch(app: Path, out: dict, tmp: Path, http_port: int, mcp_port: int) -> None:
    exe = app / "Contents" / "MacOS" / "PhoneCtl"
    data = tmp / "data-launch"
    data.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.update({
        "PHONECTL_ELECTRON_NO_WINDOW": "1",
        "PHONECTL_DATA": str(data),
        "PHONECTL_HTTP_PORT": str(http_port),
        "PHONECTL_MCP_PORT": str(mcp_port),
        "PHONECTL_VISION_PORT": str(http_port + 2),
        "PHONECTL_ELECTRON_CDP_PORT": str(http_port + 5),
        "PHONECTL_WDA_URL": "http://127.0.0.1:9",
        "PHONECTL_ELECTRON_HEALTH_WAIT_MS": "40000",
    })
    log_f = open(tmp / "app.log", "wb")
    # 独立 user-data-dir：避免与用户正在运行的 PhoneCtl 抢单实例锁（否则立刻 app.quit、/health 永远起不来）
    udd = tmp / "udd"
    udd.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen([str(exe), f"--user-data-dir={udd}"], stdout=log_f, stderr=log_f, env=env)
    base = f"http://127.0.0.1:{http_port}"
    try:
        deadline = time.time() + 45
        healthy = False
        while time.time() < deadline:
            if proc.poll() is not None:
                break
            if http("GET", base + "/health", timeout=1.0)[0] == 200:
                healthy = True
                break
            time.sleep(0.4)
        out["launch_health"] = healthy
        if not healthy:
            out["errors"].append(f"Electron 启动后 /health 未就绪（rc={proc.poll()}，日志见 {tmp / 'app.log'}）")
            return
        token = (data / "token").read_text(encoding="utf-8").strip() if (data / "token").is_file() else ""
        out["launch_token_file"] = bool(token)
        out["launch_profiles_seeded"] = (data / "profiles" / "flows.json").is_file()
        if not out["launch_profiles_seeded"]:
            out["errors"].append("启动后数据目录没有 profiles/flows.json（随包默认流程未铺入 → 流程面板会 400）")
        out["launch_index"] = http("GET", base + "/", timeout=5)[0]
        out["launch_devices_401"] = http("GET", base + "/devices", timeout=5)[0] == 401
        out["launch_devices_200"] = http("GET", base + "/devices", token=token, timeout=10)[0] == 200
        st = http("GET", base + "/client/status", token=token, timeout=10)
        out["launch_client_status"] = st[0] == 200
        if st[0] == 200:
            try:
                sd = json.loads(st[1])
                out["launch_frozen"] = bool(sd.get("frozen"))
                lby = {c.get("name"): c for c in sd.get("checks", []) if isinstance(c, dict)}
                for nm, key in (("vision", "launch_vision_ok"), ("coredevice", "launch_coredevice_ok"),
                                ("iphone_use", "launch_iphone_use_ok"), ("node", "launch_node_ok"),
                                ("web_cdp", "launch_web_cdp_ok")):
                    out[key] = bool((lby.get(nm) or {}).get("ok"))
                    if not out[key]:
                        out["errors"].append(f"启动后自检 {nm} 未通过: {(lby.get(nm) or {}).get('detail')!r}")
            except Exception:  # noqa: BLE001
                out["launch_frozen"] = False
        # 内置视觉服务：serve 进程内线程起的 HTTP 服务
        vis_port = http_port + 2
        out["launch_vision_health"] = http("GET", f"http://127.0.0.1:{vis_port}/health", timeout=3)[0] == 200
        if not out["launch_vision_health"]:
            out["errors"].append(f"内置视觉服务 127.0.0.1:{vis_port}/health 不可达")
        # Electron 自带 Chromium 远程调试（供 Web 自动化 CDP）
        cdp_port = http_port + 5
        out["launch_cdp_version"] = http("GET", f"http://127.0.0.1:{cdp_port}/json/version", timeout=3)[0] == 200
        for k in ("launch_index",):
            if out.get(k) != 200:
                out["errors"].append(f"{k} 期望 200，实际 {out.get(k)}")
        if not (out.get("launch_devices_401") and out.get("launch_devices_200") and out.get("launch_client_status")):
            out["errors"].append("启动后端点校验失败（devices 401/200 或 /client/status）")
        if not out.get("launch_frozen"):
            out["errors"].append("启动后的 /client/status 未显示 frozen=打包运行时")
    finally:
        try:
            proc.send_signal(signal.SIGTERM)
        except Exception:  # noqa: BLE001
            pass
        gone = False
        for _ in range(40):
            if proc.poll() is not None:
                gone = True
                break
            time.sleep(0.25)
        if not gone:
            proc.kill()
        # 退出后边车应被一起带走：端口不再监听（最多等 8s）
        freed = False
        for _ in range(32):
            if not port_open(http_port):
                freed = True
                break
            time.sleep(0.25)
        out["launch_port_freed_after_quit"] = freed
        if not freed:
            out["errors"].append(f"退出后控制面端口 {http_port} 仍在监听（边车没被带走）")
        # 内置视觉服务也要随边车退出
        vis_freed = False
        for _ in range(20):
            if not port_open(http_port + 2):
                vis_freed = True
                break
            time.sleep(0.2)
        out["launch_vision_port_freed"] = vis_freed
        if not vis_freed:
            out["errors"].append(f"退出后内置视觉端口 {http_port + 2} 仍在监听")
            pids = run(["/bin/sh", "-c", f"lsof -ti tcp:{http_port} | xargs kill -9 2>/dev/null; true"], 15)
            _ = pids
        log_f.close()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Electron 壳验收（dmg/app → 结构 + 边车 + 真实启动）")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--dmg", help="挂载 dmg 并验收其中的 PhoneCtl.app")
    g.add_argument("--app", help="直接验收已解包的 PhoneCtl.app")
    ap.add_argument("--no-launch", action="store_true", help="不启动 GUI（只查结构 + 边车自检）")
    ap.add_argument("--http-port", type=int, default=18866)
    ap.add_argument("--mcp-port", type=int, default=18867)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    tmp = Path(tempfile.mkdtemp(prefix="phonectl-electron-smoke-"))
    out: dict = {"ok": False, "checks": {}, "errors": []}
    mount: Path | None = None
    try:
        if a.dmg:
            dmg = Path(a.dmg).expanduser().resolve()
            if not dmg.is_file():
                print(f"✘ dmg 不存在: {dmg}", file=sys.stderr)
                return 2
            mount = tmp / "mnt"
            mount.mkdir()
            att = run(["hdiutil", "attach", str(dmg), "-nobrowse", "-noautoopen", "-mountpoint", str(mount)], 120)
            if att.returncode != 0:
                print(f"✘ 挂载 dmg 失败: {att.stderr[:200]}", file=sys.stderr)
                return 2
            app = mount / "PhoneCtl.app"
            out["dmg_readme"] = (mount / "README.txt").is_file()
            if not out["dmg_readme"]:
                out["errors"].append("dmg 根目录缺 README.txt")
            out["dmg_applications_link"] = (mount / "Applications").exists()
        else:
            app = Path(a.app).expanduser().resolve()
        if not app.is_dir():
            print(f"✘ 找不到 app: {app}", file=sys.stderr)
            return 2

        check_bundle(app, out)
        check_sidecar_status(app, out, tmp)
        if not a.no_launch:
            check_launch(app, out, tmp, a.http_port, a.mcp_port)
        else:
            out["launch_skipped"] = True
        out["ok"] = not out["errors"]
    finally:
        if mount is not None:
            run(["hdiutil", "detach", str(mount), "-quiet"], 60)
        shutil.rmtree(tmp, ignore_errors=True)

    if a.json:
        print(json.dumps(out, ensure_ascii=False))
    else:
        for k, v in out["checks"].items():
            print(f"  {k}: {v}")
        print(("✔ electron-smoke ok" if out["ok"] else "✘ electron-smoke 失败: " + "; ".join(out["errors"])))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
