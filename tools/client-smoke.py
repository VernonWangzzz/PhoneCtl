#!/usr/bin/env python3
"""打包产物无人值守冒烟：挂载 dmg → 以「Finder 双击」条件（cwd=/、干净数据目录、PATH 剥空）起 serve
→ 校验关键端点与内置资源。用来防「dmg 装上打开是空白页 / 启动即崩 / 缺内置二进制」这类回归。

用法：
  python3 tools/client-smoke.py --dmg dist/releases/v0.1.0/PhoneCtl-0.1.0.dmg
  python3 tools/client-smoke.py --dmg ... --port 18999 --json
  python3 tools/client-smoke.py --app /Applications/PhoneCtl.app     # 已安装的 .app 也能测
退出码：0 通过 / 1 失败 / 2 参数或产物缺失。
"""
from __future__ import annotations

import argparse
import json
import os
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

TOKEN = "smoke-token-0001"


def _free_port(preferred: int) -> int:
    for p in (preferred, 0):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", p))
                return s.getsockname()[1]
            except OSError:
                continue
    raise RuntimeError("找不到可用端口")


def _http(method: str, url: str, token: str | None = None, timeout: float = 5.0) -> tuple[int, bytes]:
    req = urllib.request.Request(url, method=method)
    if token:
        req.add_header("X-PhoneCtl-Token", token)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return int(getattr(r, "status", r.getcode())), r.read()
    except urllib.error.HTTPError as e:
        return int(e.code), e.read()
    except Exception:  # noqa: BLE001
        return 0, b""


def _wait_health(base: str, proc: subprocess.Popen, deadline_s: float) -> bool:
    end = time.time() + deadline_s
    while time.time() < end:
        code, _ = _http("GET", base + "/health", timeout=1.0)
        if code == 200:
            return True
        if proc.poll() is not None:
            return False
        time.sleep(0.4)
    return False


def _find_app(mnt: Path) -> Path | None:
    for p in sorted(mnt.glob("*.app")):
        return p
    return None


def run(dmg: str | None = None, app: str | None = None, port: int = 18899,
        timeout_s: float = 25.0, keep: bool = False) -> dict:
    res: dict = {"ok": False, "errors": [], "checks": {}}
    tmp = Path(tempfile.mkdtemp(prefix="phonectl-smoke-"))
    mnt = tmp / "mnt"
    mnt.mkdir()
    attached = False
    proc: subprocess.Popen | None = None
    try:
        if app:
            app_path = Path(app).expanduser().resolve()
            if not app_path.is_dir():
                res["errors"].append(f"app 不存在: {app_path}")
                return res
        else:
            dmg_path = Path(dmg or "").expanduser()
            if not dmg_path.is_file():
                res["errors"].append(f"dmg 不存在: {dmg_path}")
                return res
            r = subprocess.run(["hdiutil", "attach", str(dmg_path), "-nobrowse", "-noautoopen",
                                "-mountpoint", str(mnt)], capture_output=True, text=True, timeout=120)
            if r.returncode != 0:
                res["errors"].append(f"hdiutil attach 失败: {r.stderr.strip()[:200]}")
                return res
            attached = True
            found = _find_app(mnt)
            if not found:
                res["errors"].append(f"dmg 里没有 .app: {sorted(p.name for p in mnt.iterdir())}")
                return res
            app_path = found
        res["app"] = str(app_path)
        # 两种壳：原生启动器（Resources/runtime/phonectl）与 Electron 壳（Resources/bin/phonectl）
        res_dir = app_path / "Contents" / "Resources"
        runtime = res_dir / "runtime"
        for cand in (res_dir / "runtime", res_dir / "bin"):
            if (cand / "phonectl").is_file():
                runtime = cand
                break
        internal = runtime / "_internal"
        exe = runtime / "phonectl"
        res["layout"] = "electron" if runtime.name == "bin" else "native"
        if not exe.is_file():
            res["errors"].append(f"缺少内置运行时可执行文件: {exe}")
            return res

        # ---- 1) 静态资源：必须在包里（离线可用）
        static = _static_paths(internal, is_win=sys.platform == "win32")
        for k, p in static.items():
            res["checks"][k] = p.is_file()
            if not p.is_file():
                res["errors"].append(f"打包缺文件 {k}: {p}")

        _exercise(exe, tmp, port, timeout_s, res)
        res["ok"] = not res["errors"]
        return res
    finally:
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=8)
            except Exception:  # noqa: BLE001
                try:
                    os.kill(proc.pid, signal.SIGKILL)
                except Exception:  # noqa: BLE001
                    pass
        if attached:
            subprocess.run(["hdiutil", "detach", str(mnt)], capture_output=True, timeout=60)
        if not keep:
            shutil.rmtree(tmp, ignore_errors=True)



def _exercise(exe: Path, tmp: Path, port: int, timeout_s: float, res: dict) -> None:
    """起 serve（干净数据目录 + 精简环境）并校验关键端点与内置资源（mac 原生/Electron 壳与 Windows zip 共用）。"""
    # ---- 2) 以「Finder 双击」条件起 serve：cwd=/、干净数据目录、PATH 剥空
    p = _free_port(port)
    base = f"http://127.0.0.1:{p}"
    data_dir = tmp / "data"
    data_dir.mkdir()
    is_win = sys.platform == "win32"
    env = {
        "HOME": os.environ.get("HOME", str(tmp)),
        "PHONECTL_DATA": str(data_dir),
        "PHONECTL_HTTP_PORT": str(p),
        "PHONECTL_MCP_PORT": str(_free_port(p + 1 if p > 1024 else 0)),
        "PHONECTL_TOKEN": TOKEN,
        "PHONECTL_SCRCPY_AUTODOWNLOAD": "0",
        "PATH": "/usr/bin:/bin",
    }
    if is_win:
        # Windows：保留系统 PATH（System32 等必须能起），数据目录/数据根指到临时目录
        env["PATH"] = os.environ.get("PATH", "")
        env["LOCALAPPDATA"] = str(tmp / "localappdata")
        env["APPDATA"] = str(tmp / "appdata")
        env["USERPROFILE"] = str(tmp / "profile")
        env["SYSTEMROOT"] = os.environ.get("SYSTEMROOT", r"C:\\Windows")
    log = open(data_dir / "serve.log", "wb")
    if is_win:
        proc = subprocess.Popen([str(exe), "serve"], cwd=str(data_dir), env=env, stdout=log, stderr=log,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    else:
        proc = subprocess.Popen([str(exe), "serve"], cwd="/", env=env, stdout=log, stderr=log,
                                start_new_session=True)
    try:
        healthy = _wait_health(base, proc, timeout_s)
        res["checks"]["health"] = healthy
        if not healthy:
            tail = (data_dir / "serve.log").read_text(encoding="utf-8", errors="replace")[-400:]
            res["errors"].append(f"控制面未健康（{base}/health）: {tail}")
            return

        # ---- 3) 关键端点
        code, body = _http("GET", base + "/")
        res["checks"]["index_http"] = code
        res["checks"]["index_has_devices"] = b'id="devices"' in body
        if code != 200 or not res["checks"]["index_has_devices"]:
            res["errors"].append(f"GET / 异常: http={code} bytes={len(body)}")

        for path in ("/web/js/main.js", "/web/css/tokens.css", "/web/rev"):
            code, _ = _http("GET", base + path)
            res["checks"][f"GET {path}"] = code
            if code != 200:
                res["errors"].append(f"GET {path} 期望 200，实际 {code}")

        code_no, _ = _http("GET", base + "/devices")
        code_yes, body_yes = _http("GET", base + "/devices", token=TOKEN)
        res["checks"]["devices_no_token_http"] = code_no
        res["checks"]["devices_token_http"] = code_yes
        if code_no != 401:
            res["errors"].append(f"/devices 无 token 期望 401，实际 {code_no}")
        if code_yes != 200 or not body_yes.startswith(b"["):
            res["errors"].append(f"/devices 带 token 期望 200+JSON 数组，实际 {code_yes}")

        # ---- 4) 内置二进制能被识别（PATH 剥空 + 客户端状态接口）
        code_cs, body_cs = _http("GET", base + "/client/status", token=TOKEN)
        res["checks"]["client_status_http"] = code_cs
        if code_cs != 200:
            res["errors"].append(f"/client/status 期望 200，实际 {code_cs}")
        try:
            st = json.loads(body_cs)
        except Exception:  # noqa: BLE001
            st = {}
            res["errors"].append("/client/status 返回非 JSON")
        by = {c.get("name"): c for c in st.get("checks", []) if isinstance(c, dict)}
        bundled = {}
        for name in ("android_adb", "ffmpeg"):
            c = by.get(name) or {}
            detail = str(c.get("detail") or "")
            bundled[name] = bool(c.get("ok")) and ("内置" in detail or "assets/bin" in detail)
            if not bundled[name]:
                res["errors"].append(f"/client/status {name} 未命中内置二进制: ok={c.get('ok')} detail={detail}")
        res["checks"]["doctor_bundled"] = bundled
        scrcpy_chk = by.get("scrcpy_server") or {}
        res["checks"]["scrcpy_ok"] = bool(scrcpy_chk.get("ok"))
        if not res["checks"]["scrcpy_ok"]:
            res["errors"].append(f"/client/status scrcpy_server 未就绪: {scrcpy_chk.get('detail')}")
        mode = str((by.get("client_mode") or {}).get("detail") or "")
        if "打包" not in mode:
            res["errors"].append(f"client_mode 未显示打包运行时（frozen）：{mode or '缺失'}")

    finally:
        _stop_proc(proc)


def _stop_proc(proc: subprocess.Popen) -> None:
    """结束 serve 子进程（POSIX SIGTERM→SIGKILL；Windows taskkill /T /F）。"""
    try:
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except Exception:  # noqa: BLE001
            pass
    except Exception:  # noqa: BLE001
        pass
    if proc.poll() is None:
        try:
            if sys.platform == "win32":
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                               capture_output=True, timeout=15)
            else:
                os.kill(proc.pid, signal.SIGKILL)
        except Exception:  # noqa: BLE001
            pass


def _static_paths(internal: Path, *, is_win: bool = False) -> dict[str, Path]:
    """包里必须有的静态资源（离线可用）；Windows 用 .exe 名。"""
    exe = (lambda n: n + ".exe") if is_win else (lambda n: n)
    return {
        "web_index": internal / "web" / "index.html",
        "web_main_js": internal / "web" / "js" / "main.js",
        "host_bridge_js": internal / "runtime" / "js" / "host_bridge.js",
        "scrcpy_bundled": internal / "assets" / "scrcpy" / "scrcpy-server-v5.1",
        "adb_bundled": internal / "assets" / "bin" / exe("adb"),
        "ffmpeg_bundled": internal / "assets" / "bin" / exe("ffmpeg"),
        "node_bundled": internal / "assets" / "bin" / exe("node"),
        "iphone_use_bundled": internal / "iphone-use" / "server" / "iphone_use.py",
        "vision_model": internal / "assets" / "bin" / "models" / "yolox_tiny.onnx",
        "licenses": internal / "licenses" / "THIRD_PARTY_LICENSES.md",
    }


def _extract_zip_safe(zip_path: Path, dest: Path) -> list[str]:
    """解压 zip 到 dest（拒绝绝对路径 / `..` / 符号链接），返回成员名列表（统一 `/`）。"""
    import zipfile

    names: list[str] = []
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            n = info.filename.replace("\\", "/")
            if n.endswith("/"):
                continue
            if n.startswith("/") or n.startswith("../") or "/../" in n or n == ".." or ":" in n.split("/")[0]:
                raise ValueError(f"非法 zip 成员: {info.filename}")
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise ValueError(f"zip 不支持符号链接成员: {info.filename}")
            target = dest / n
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as fsrc, open(target, "wb") as fdst:
                shutil.copyfileobj(fsrc, fdst)
            names.append(n)
    return names


def run_zip(zip_path: str | Path, port: int = 18899, timeout_s: float = 25.0, keep: bool = False) -> dict:
    """Windows 绿色 zip 冒烟：解压 → 布局/静态资源检查 → 起 phonectl.exe serve → 校验端点。"""
    res: dict = {"ok": False, "errors": [], "checks": {}, "layout": "win-zip"}
    zp = Path(zip_path).expanduser()
    if not zp.is_file():
        res["errors"].append(f"zip 不存在: {zp}")
        return res
    tmp = Path(tempfile.mkdtemp(prefix="phonectl-smoke-win-"))
    try:
        try:
            names = _extract_zip_safe(zp, tmp)
        except Exception as exc:  # noqa: BLE001
            res["errors"].append(f"解压失败: {exc}")
            return res
        res["zip"] = str(zp)
        # 根级 PhoneCtl.exe（兼容带/不带顶层目录两种 electron-builder 布局）
        exes = sorted((n for n in names if n.rsplit("/", 1)[-1].lower() == "phonectl.exe"),
                      key=lambda n: (n.count("/"), len(n)))
        if not exes:
            res["errors"].append("zip 里没有 PhoneCtl.exe")
            return res
        root = tmp / exes[0].rsplit("/", 1)[0] if "/" in exes[0] else tmp
        res["root"] = str(root)
        if not any(n.rsplit("/", 1)[-1].lower() == "readme.txt" and n.count("/") <= 1 for n in names):
            res["errors"].append("zip 缺少 README.txt（首次打开说明）")
        exe = tmp / "resources" / "bin" / "phonectl.exe"
        # 若带顶层目录，exe 在 <顶层目录>/resources/bin/phonectl.exe
        if not exe.is_file() and (root / "resources" / "bin" / "phonectl.exe").is_file():
            exe = root / "resources" / "bin" / "phonectl.exe"
        internal = exe.parent / "_internal"
        res["checks"]["phonectl_exe"] = exe.is_file()
        if not exe.is_file():
            res["errors"].append(f"缺少内置运行时: {exe}")
            return res
        for k, p in _static_paths(internal, is_win=True).items():
            res["checks"][k] = p.is_file()
            if not p.is_file():
                res["errors"].append(f"打包缺文件 {k}: {p}")
        # 静态资源缺失时不起进程，便于无 Windows/无 exe 的环境跑单测
        if res["errors"]:
            return res
        _exercise(exe, tmp, port, timeout_s, res)
        res["ok"] = not res["errors"]
        return res
    finally:
        if not keep:
            shutil.rmtree(tmp, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="PhoneCtl 打包产物冒烟（dmg/app 或 Windows zip → 起 serve → 校验端点与内置资源）")
    ap.add_argument("--dmg", default=None, help="要测的 dmg 路径（macOS）")
    ap.add_argument("--app", default=None, help="已安装/已构建的 PhoneCtl.app 路径（macOS，与 --dmg 二选一）")
    ap.add_argument("--zip", default=None, help="Windows 绿色 zip 路径（PhoneCtl-<ver>-win-x64.zip）")
    ap.add_argument("--port", type=int, default=18899)
    ap.add_argument("--timeout", type=float, default=25.0, help="等待 /health 的秒数")
    ap.add_argument("--keep", action="store_true", help="保留临时目录（排查用）")
    ap.add_argument("--json", action="store_true", help="只输出一行 JSON")
    a = ap.parse_args(argv)
    if not a.dmg and not a.app and not a.zip:
        print("✘ 需要 --dmg <path>、--app <PhoneCtl.app> 或 --zip <win zip>", file=sys.stderr)
        return 2
    if a.zip and not Path(a.zip).expanduser().is_file():
        print(f"✘ zip 不存在: {a.zip}", file=sys.stderr)
        return 2
    if a.dmg and not Path(a.dmg).expanduser().is_file():
        print(f"✘ dmg 不存在: {a.dmg}", file=sys.stderr)
        return 2
    if a.app and not Path(a.app).expanduser().is_dir():
        print(f"✘ app 不存在: {a.app}", file=sys.stderr)
        return 2
    if a.zip:
        res = run_zip(a.zip, port=a.port, timeout_s=a.timeout, keep=a.keep)
    else:
        res = run(a.dmg, a.app, port=a.port, timeout_s=a.timeout, keep=a.keep)
    c = res.get("checks", {})
    summary = {
        "ok": res["ok"],
        "health": "200" if c.get("health") else "fail",
        "index": c.get("index_http"),
        "index_has_devices": c.get("index_has_devices"),
        "js": c.get("GET /web/js/main.js"),
        "css": c.get("GET /web/css/tokens.css"),
        "rev": c.get("GET /web/rev"),
        "devices_401": c.get("devices_no_token_http") == 401,
        "devices_200": c.get("devices_token_http") == 200,
        "scrcpy_bundled": bool(c.get("scrcpy_bundled")),
        "adb_bundled": bool(c.get("adb_bundled")),
        "ffmpeg_bundled": bool(c.get("ffmpeg_bundled")),
        "doctor_ok": bool(c.get("doctor_bundled") and all(c["doctor_bundled"].values())),
        "errors": res["errors"],
    }
    if a.json:
        print(json.dumps(summary, ensure_ascii=False))
    else:
        print("== client-smoke ==")
        for k, v in summary.items():
            if k != "errors":
                print(f"  {k}: {v}")
        for e in res["errors"]:
            print(f"  ✘ {e}", file=sys.stderr)
        print("client-smoke ok" if summary["ok"] else "client-smoke FAILED")
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
