from __future__ import annotations

import sys
from pathlib import Path

from phonectl import platforms


def test_data_root_per_platform(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("PHONECTL_DATA", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "AppData" / "Local"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))

    monkeypatch.setattr(sys, "platform", "darwin")
    assert platforms.data_root() == Path.home() / "Library" / "Application Support" / "phone-ctl"

    monkeypatch.setattr(sys, "platform", "win32")
    assert platforms.data_root() == tmp_path / "AppData" / "Local" / "phone-ctl"

    monkeypatch.setattr(sys, "platform", "linux")
    assert platforms.data_root() == tmp_path / "xdg" / "phone-ctl"

    monkeypatch.delenv("XDG_DATA_HOME")
    assert platforms.data_root() == Path.home() / ".local" / "share" / "phone-ctl"


def test_bin_name_windows_exe(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    assert platforms.bin_name("adb") == "adb"
    monkeypatch.setattr(sys, "platform", "win32")
    assert platforms.bin_name("adb") == "adb.exe"
    assert platforms.bin_name("ffmpeg") == "ffmpeg.exe"


def test_open_url_command_per_platform(monkeypatch):
    calls: list[list[str]] = []

    class R:
        returncode = 0
        stdout = ""
        stderr = ""

    def runner(cmd):
        calls.append(list(cmd))
        return R()

    monkeypatch.delenv("PHONECTL_OPEN_CMD", raising=False)
    monkeypatch.setattr(sys, "platform", "darwin")
    platforms.open_url("http://127.0.0.1:8840/?token=abc", runner=runner)
    assert calls[-1] == ["open", "http://127.0.0.1:8840/?token=abc"]

    monkeypatch.setattr(sys, "platform", "linux")
    platforms.open_url("http://x/", runner=runner)
    assert calls[-1] == ["xdg-open", "http://x/"]


def test_open_url_env_override(monkeypatch):
    calls: list[list[str]] = []

    class R:
        returncode = 0
        stdout = ""
        stderr = ""

    monkeypatch.setenv("PHONECTL_OPEN_CMD", "echo")
    monkeypatch.setattr(sys, "platform", "darwin")
    platforms.open_url("http://x/", runner=lambda cmd: (calls.append(list(cmd)), R())[1])
    assert calls == [["echo", "http://x/"]]


def test_pids_on_port_parses_lsof(monkeypatch):
    class R:
        returncode = 0
        stdout = "123\n456\n\n"
        stderr = ""

    monkeypatch.setattr(sys, "platform", "darwin")
    pids = platforms.pids_on_port(8840, runner=lambda cmd: R())
    assert pids == [123, 456]


def test_pids_on_port_parses_windows_netstat(monkeypatch):
    sample = (
        "  Active Connections\n\n"
        "  Proto  Local Address          Foreign Address        State           PID\n"
        "  TCP    127.0.0.1:8840         0.0.0.0:0              LISTENING       4321\n"
        "  TCP    127.0.0.1:88400        0.0.0.0:0              LISTENING       9999\n"
        "  TCP    127.0.0.1:18840        0.0.0.0:0              LISTENING       7777\n"
    )

    class R:
        returncode = 0
        stdout = sample
        stderr = ""

    monkeypatch.setattr(sys, "platform", "win32")
    pids = platforms.pids_on_port(8840, runner=lambda cmd: R())
    assert pids == [4321]  # 不能把 :88400 / :18840 也匹配进来


def test_kill_pid_windows_uses_taskkill(monkeypatch):
    calls: list[list[str]] = []

    class R:
        returncode = 0
        stdout = ""
        stderr = ""

    monkeypatch.setattr(sys, "platform", "win32")
    ok = platforms.kill_pid(1234, runner=lambda cmd: (calls.append(list(cmd)), R())[1])
    assert ok is True and calls == [["taskkill", "/PID", "1234", "/T", "/F"]]


def test_kill_pid_posix_missing_process(monkeypatch):
    import os as _os

    def boom(pid, sig):
        raise ProcessLookupError

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(_os, "kill", boom)
    assert platforms.kill_pid(999999) is False


def test_show_error_dialog_osascript_and_fallback(monkeypatch, capsys):
    calls: list[list[str]] = []

    class R:
        def __init__(self, rc=0):
            self.returncode = rc
            self.stdout = ""
            self.stderr = ""

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.delenv("PHONECTL_NO_GUI_DIALOG", raising=False)
    platforms.show_error_dialog("标题", '带"引号"的消息', runner=lambda cmd: (calls.append(list(cmd)), R(0))[1])
    assert calls and calls[0][0] == "osascript"
    assert 'display alert "标题"' in calls[0][2] and '\\"引号\\"' in calls[0][2]

    # osascript 失败 → 回落 stderr
    platforms.show_error_dialog("标题", "消息", runner=lambda cmd: R(1))
    assert "标题: 消息" in capsys.readouterr().err


def test_show_error_dialog_disabled_by_env(monkeypatch, capsys):
    monkeypatch.setenv("PHONECTL_NO_GUI_DIALOG", "1")
    platforms.show_error_dialog("T", "M", runner=lambda cmd: None)
    assert "T: M" in capsys.readouterr().err


def test_is_frozen(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    assert platforms.is_frozen() is False
    monkeypatch.setattr(sys, "_MEIPASS", "/tmp/meipass", raising=False)
    assert platforms.is_frozen() is True
