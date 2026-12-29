"""客户端启动逻辑（跨平台，一份实现 mac/Windows 共用）。

`phonectl client launch`：健康检查 → 已运行就直接带 token 打开设备墙；否则
`setup --non-interactive` → 后台起 `serve` → 等 /health → 打开 `http://127.0.0.1:8840/?token=…`。
失败时弹系统对话框（platforms.show_error_dialog）并返回非 0，日志留在 data_root。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

from phonectl import platforms


def default_url() -> str:
    port = os.environ.get("PHONECTL_HTTP_PORT", "8840")
    return os.environ.get("PHONECTL_URL") or f"http://127.0.0.1:{port}"


def _healthy(url: str, timeout: float = 1.0) -> bool:
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/health", timeout=timeout) as r:
            return 200 <= int(getattr(r, "status", r.getcode())) < 300
    except Exception:  # noqa: BLE001
        return False


def _token_from(data_dir: Path) -> str:
    if os.environ.get("PHONECTL_TOKEN"):
        return os.environ["PHONECTL_TOKEN"].strip()
    p = data_dir / "token"
    try:
        return p.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _serve_cmd() -> list[str]:
    """后台起 serve 的命令：冻结态 `sys.executable serve`；源码态 `python -m phonectl serve`。"""
    if platforms.is_frozen():
        return [sys.executable, "serve"]
    return [sys.executable, "-m", "phonectl", "serve"]


def _setup_cmd() -> list[str]:
    if platforms.is_frozen():
        return [sys.executable, "setup", "--non-interactive"]
    return [sys.executable, "-m", "phonectl", "setup", "--non-interactive"]


def _child_env() -> dict[str, str]:
    """子进程环境：强制行缓冲（重定向到日志文件时也能立刻看到输出）+ 源码模式补 PYTHONPATH。

    注意：cwd 是数据目录，所以源码模式下 `python -m phonectl` 必须靠 PYTHONPATH 找到仓库。
    """
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    if not platforms.is_frozen():
        root = str(Path(__file__).resolve().parents[1])
        pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = root + (os.pathsep + pp if pp else "")
    return env


def spawn_serve(data_dir: Path) -> subprocess.Popen:
    """后台（脱离会话）启动 serve，stdout/stderr 追加到 data_dir/desktop-serve.log。"""
    data_dir.mkdir(parents=True, exist_ok=True)
    log = open(data_dir / "desktop-serve.log", "ab", buffering=0)
    kwargs: dict[str, Any] = {"cwd": str(data_dir), "stdin": subprocess.DEVNULL, "stdout": log, "stderr": log}
    kwargs["env"] = _child_env()
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(
            subprocess, "DETACHED_PROCESS", 0
        )
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen(_serve_cmd(), **kwargs)


LOCK_NAME = ".launch.lock"
LAUNCH_LOG = "desktop-launch.log"
LOCK_STALE_S = 120.0


class LaunchLock:
    """数据目录里的原子互斥（mkdir 原子性）：并发双击只让一个流程真正起 serve。"""

    def __init__(self, data_dir: Path, *, stale_s: float = LOCK_STALE_S):
        self.dir = Path(data_dir) / LOCK_NAME
        self.stale_s = stale_s

    def _stale(self) -> bool:
        try:
            age = time.time() - self.dir.stat().st_mtime
        except OSError:
            return False
        return age > self.stale_s

    def acquire(self, timeout: float = 15.0, poll_s: float = 0.2) -> bool:
        deadline = time.time() + max(0.0, timeout)
        while True:
            try:
                os.mkdir(self.dir)
                try:
                    (self.dir / "pid").write_text(str(os.getpid()), encoding="utf-8")
                except OSError:
                    pass
                return True
            except FileExistsError:
                if self._stale():
                    shutil.rmtree(self.dir, ignore_errors=True)
                    continue
                if time.time() >= deadline:
                    return False
                time.sleep(poll_s)
            except OSError:
                return False

    def release(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)

    def __enter__(self) -> "LaunchLock":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.release()


def log_launch(data_dir: Path, record: dict[str, Any]) -> None:
    """追加一行 JSON 到 desktop-launch.log（失败静默，不影响启动）。"""
    rec = {"at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), **record}
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        with open(Path(data_dir) / LAUNCH_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass


def launch(cfg: Any, *, url: str | None = None, open_browser: bool = True,
           wait_s: float = 20.0, poll_s: float = 0.5) -> dict[str, Any]:
    """返回 {ok, opened, started, url, log, error}；不改 sys.exit，由 CLI 决定退出码。

    并发安全：数据目录 `.launch.lock`（mkdir 原子）保证并发双击只让一个流程真正起 serve；
    另一步骤会在锁内复查 /health，拿到锁时可能控制面已被别人拉起来了。
    每次启动都会往 `desktop-launch.log` 追加一行 JSON（时间/url/是否已运行/耗时/结果）。
    """
    t0 = time.time()
    url = (url or default_url()).rstrip("/")
    data_dir = Path(cfg.data_root)
    log_path = data_dir / "desktop-serve.log"
    token = _token_from(data_dir)
    open_target = f"{url}/?token={token}" if token else url

    def _finish(res: dict[str, Any], *, already: bool) -> dict[str, Any]:
        log_launch(data_dir, {"event": "launch", "url": _safe_url(res.get("url", url)), "already_running": already,
                              "ok": bool(res.get("ok")), "started": bool(res.get("started")),
                              "elapsed_ms": int((time.time() - t0) * 1000),
                              "error": str(res.get("error") or "")[:200]})
        return res

    if _healthy(url):
        if open_browser:
            platforms.open_url(open_target)
        return _finish({"ok": True, "opened": bool(open_browser), "started": False, "url": open_target,
                        "log": str(log_path)}, already=True)

    data_dir.mkdir(parents=True, exist_ok=True)
    lock = LaunchLock(data_dir)
    if not lock.acquire(timeout=min(wait_s, 15.0)):
        # 另一个启动流程正在跑：再探一次健康（可能是它刚起来），否则明确报忙
        if _healthy(url):
            token = _token_from(data_dir)
            open_target = f"{url}/?token={token}" if token else url
            if open_browser:
                platforms.open_url(open_target)
            return _finish({"ok": True, "opened": bool(open_browser), "started": False, "url": open_target,
                            "log": str(log_path)}, already=True)
        msg = "另一个启动流程正在进行中；稍等几秒重试（或查看 desktop-launch.log）"
        return _finish({"ok": False, "opened": False, "started": False, "url": _safe_url(url),
                        "log": str(log_path), "error": "launch_busy"}, already=False)
    try:
        if _healthy(url):  # 锁内复查：前一个流程可能刚拉起来并释放了锁
            token = _token_from(data_dir)
            open_target = f"{url}/?token={token}" if token else url
            if open_browser:
                platforms.open_url(open_target)
            return _finish({"ok": True, "opened": bool(open_browser), "started": False,
                            "url": open_target, "log": str(log_path)}, already=True)

        with open(data_dir / "desktop-setup.log", "ab") as out:
            try:
                kw: dict[str, Any] = {"cwd": str(data_dir), "stdout": out, "stderr": out, "timeout": 60,
                                      "env": _child_env()}
                subprocess.run(_setup_cmd(), **kw)
            except Exception:  # noqa: BLE001 - setup 失败不致命，serve 会自己建目录
                pass
        try:
            proc = spawn_serve(data_dir)
        except Exception as exc:  # noqa: BLE001
            msg = f"无法启动控制面: {type(exc).__name__}: {exc}\n日志: {log_path}"
            platforms.show_error_dialog("PhoneCtl 启动失败", msg)
            return _finish({"ok": False, "opened": False, "started": False, "url": url,
                            "log": str(log_path), "error": msg}, already=False)

        deadline = time.time() + wait_s
        while time.time() < deadline:
            if _healthy(url):
                token = _token_from(data_dir)
                open_target = f"{url}/?token={token}" if token else url
                if open_browser:
                    platforms.open_url(open_target)
                return _finish({"ok": True, "opened": bool(open_browser), "started": True, "url": open_target,
                                "log": str(log_path), "pid": getattr(proc, "pid", None)}, already=False)
            if proc.poll() is not None:
                break
            time.sleep(poll_s)

        msg = f"控制面启动超时，请查看 {log_path}"
        platforms.show_error_dialog("PhoneCtl 启动失败", msg)
        return _finish({"ok": False, "opened": False, "started": True, "url": url,
                        "log": str(log_path), "error": msg}, already=False)
    finally:
        lock.release()


def _safe_url(url: str) -> str:
    """日志里不落 token 明文。"""
    if "token=" not in url:
        return url
    head, _, tail = url.partition("token=")
    val, sep, rest = tail.partition("&")
    return f"{head}token=***{sep}{rest}"
