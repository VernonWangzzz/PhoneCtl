"""`phonectl client` 各动作的实现（status/open/stop/restart/logs/doctor）。

语义：
- `status` 与 `GET /client/status` 同一份口径（`phonectl/client_info.py`）；
- `stop` 按 http 端口找监听进程（`platforms.pids_on_port`）→ SIGTERM（Windows taskkill /T /F）→ 最多等 5s；
- `restart` = stop + `client_launcher.spawn_serve` + 等 /health；
- `open` 读 `<data_root>/token` 用系统浏览器打开 `?token=`；`--no-browser` 打印打码后的 URL；
- `logs` 读 `desktop-serve.log`（尾部）；`doctor` 只返回自检项。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from phonectl import platforms
from phonectl.client_info import build_status


def mask_token(url: str) -> str:
    """打印用：把 token 参数换成前 4 位 + ***。"""
    if "token=" not in url:
        return url
    head, _, tail = url.partition("token=")
    val, sep, rest = tail.partition("&")
    masked = (val[:4] + "***") if len(val) > 4 else "***"
    return f"{head}token={masked}{sep}{rest}"


def dashboard_url(cfg: Any) -> str:
    from phonectl import client_launcher

    base = client_launcher.default_url().rstrip("/")
    token = client_launcher._token_from(Path(cfg.data_root))
    return f"{base}/?token={token}" if token else base


def cmd_status(cfg: Any) -> dict[str, Any]:
    return build_status(cfg)


def cmd_doctor(cfg: Any) -> dict[str, Any]:
    from phonectl import doctor

    return doctor.collect_checks(cfg, vision_url=getattr(cfg, "vision_url", ""), probe_wda=True)


def cmd_open(cfg: Any, *, no_browser: bool = False) -> dict[str, Any]:
    url = dashboard_url(cfg)
    if not no_browser:
        platforms.open_url(url)
    return {"ok": True, "opened": not no_browser, "url": mask_token(url)}


def cmd_stop(cfg: Any, *, wait_s: float = 5.0) -> dict[str, Any]:
    port = int(getattr(cfg, "http_port", 8840) or 8840)
    pids = platforms.pids_on_port(port)
    if not pids:
        return {"ok": False, "error": "not_running", "port": port, "killed": [], "remaining": []}
    killed: list[int] = []
    for pid in pids:
        if platforms.kill_pid(pid):
            killed.append(pid)
    deadline = time.time() + wait_s
    remaining: list[int] = []
    while time.time() < deadline:
        remaining = platforms.pids_on_port(port)
        if not remaining:
            break
        time.sleep(0.2)
    return {"ok": not remaining, "port": port, "killed": killed, "remaining": remaining}


def cmd_restart(cfg: Any, *, wait_s: float = 20.0) -> dict[str, Any]:
    from phonectl import client_launcher, platforms as _p

    stop_res = cmd_stop(cfg)
    url = client_launcher.default_url()
    data_dir = Path(cfg.data_root)
    if _p.pids_on_port(int(getattr(cfg, "http_port", 8840) or 8840)):
        return {"ok": False, "error": "stop_failed", "stop": stop_res, "url": url}
    try:
        proc = client_launcher.spawn_serve(data_dir)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"spawn_failed: {type(exc).__name__}: {exc}", "stop": stop_res, "url": url}
    deadline = time.time() + wait_s
    healthy = False
    while time.time() < deadline:
        if client_launcher._healthy(url):
            healthy = True
            break
        if getattr(proc, "poll", lambda: None)() is not None:
            break
        time.sleep(0.4)
    return {"ok": healthy, "stopped": stop_res.get("killed", []), "pid": getattr(proc, "pid", None),
            "url": mask_token(dashboard_url(cfg)) if healthy else url,
            "error": "" if healthy else f"控制面启动超时，查看 {data_dir / 'desktop-serve.log'}"}


def cmd_logs(cfg: Any, *, lines: int = 50) -> dict[str, Any]:
    data_dir = Path(cfg.data_root)
    p = data_dir / "desktop-serve.log"
    if not p.is_file():
        return {"ok": False, "error": "no_log", "path": str(p), "text": ""}
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return {"ok": False, "error": f"read_failed: {exc}", "path": str(p), "text": ""}
    tail = "\n".join(text.splitlines()[-max(1, int(lines)):])
    return {"ok": True, "path": str(p), "text": tail, "lines": len(tail.splitlines())}


def as_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False)
