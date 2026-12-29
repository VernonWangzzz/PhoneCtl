"""跨平台适配层：数据目录、打开浏览器、端口进程、错误弹窗、二进制后缀。

规则（跨平台策略）：
- 共享代码里禁止出现 `osascript` / `open ` / `~/Library/...` 之类硬编码，一律走本模块；
- 所有函数都可注入/可测（runner 参数或环境变量覆盖）。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Sequence

Runner = Callable[[Sequence[str]], Any]


def _run(cmd: Sequence[str], runner: Runner | None = None) -> subprocess.CompletedProcess | None:
    if runner is not None:
        return runner(cmd)
    return subprocess.run(list(cmd), capture_output=True, text=True, timeout=10)


def is_frozen() -> bool:
    """是否在 PyInstaller 打包后的运行时里跑。"""
    return bool(getattr(sys, "frozen", False) or getattr(sys, "_MEIPASS", None))


def data_root() -> Path:
    """平台默认数据目录（`PHONECTL_DATA` 由调用方优先判断）。"""
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "phone-ctl"
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        if base:
            return Path(base) / "phone-ctl"
        return Path.home() / "AppData" / "Local" / "phone-ctl"
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".local" / "share"
    return base / "phone-ctl"


def bin_name(name: str) -> str:
    """Windows 上二进制带 .exe 后缀。"""
    return f"{name}.exe" if sys.platform == "win32" else name


def open_url(url: str, runner: Runner | None = None) -> None:
    """用系统默认浏览器打开 URL。`PHONECTL_OPEN_CMD` 可覆盖（测试/特殊环境用）。"""
    override = os.environ.get("PHONECTL_OPEN_CMD")
    if override:
        _run([override, url], runner)
        return
    if sys.platform == "darwin":
        _run(["open", url], runner)
    elif sys.platform == "win32":
        _run(["cmd", "/c", "start", "", url], runner)
    else:
        _run(["xdg-open", url], runner)


def pids_on_port(port: int, runner: Runner | None = None) -> list[int]:
    """监听指定端口的进程 pid 列表（darwin/linux: lsof；windows: netstat）。"""
    pids: list[int] = []
    if sys.platform == "win32":
        r = _run(["netstat", "-ano", "-p", "TCP"], runner)
        out = (r.stdout or "") if r else ""
        for line in out.splitlines():
            cols = line.split()
            if len(cols) >= 5 and cols[3].upper() == "LISTENING":
                local = cols[1]
                host, _, port_s = local.rpartition(":")
                if port_s != str(port):
                    continue
                try:
                    pid = int(cols[4])
                except ValueError:
                    continue
                if pid not in pids:
                    pids.append(pid)
        return pids
    r = _run(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"], runner)
    out = (r.stdout or "") if r else ""
    for line in out.splitlines():
        line = line.strip()
        if line.isdigit() and int(line) not in pids:
            pids.append(int(line))
    return pids


def kill_pid(pid: int, runner: Runner | None = None) -> bool:
    """结束进程：POSIX 先 SIGTERM（1s 后还在再 SIGKILL）；Windows 用 taskkill /T /F。"""
    if sys.platform == "win32":
        r = _run(["taskkill", "/PID", str(pid), "/T", "/F"], runner)
        return bool(r) and r.returncode == 0
    import signal
    import time

    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return False
    except OSError:
        return False
    for _ in range(10):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        except OSError:
            return True
        time.sleep(0.1)
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass
    return True


def show_error_dialog(title: str, message: str, runner: Runner | None = None) -> None:
    """弹系统错误提示（macOS: osascript；Windows: MessageBoxW；其它写 stderr）。"""
    if os.environ.get("PHONECTL_NO_GUI_DIALOG") == "1":
        print(f"{title}: {message}", file=sys.stderr)
        return
    if sys.platform == "darwin":
        script = f'display alert {_applescript_str(title)} message {_applescript_str(message)}'
        r = _run(["osascript", "-e", script], runner)
        if r is not None and r.returncode == 0:
            return
        print(f"{title}: {message}", file=sys.stderr)
        return
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(0, str(message), str(title), 0x10)
            return
        except Exception:  # noqa: BLE001
            print(f"{title}: {message}", file=sys.stderr)
            return
    print(f"{title}: {message}", file=sys.stderr)


def _applescript_str(s: str) -> str:
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'
