from __future__ import annotations

from pathlib import Path

from phonectl import client_launcher, platforms
from phonectl.config import Config


class _Proc:
    def __init__(self, rc: int | None = None, pid: int = 4242):
        self._rc = rc
        self.pid = pid

    def poll(self):
        return self._rc


def _cfg(tmp_path: Path) -> Config:
    cfg = Config(data_root=tmp_path / "data", templates_dir=tmp_path / "t", profiles_dir=tmp_path / "p")
    cfg.ensure_dirs()
    (cfg.data_root).mkdir(parents=True, exist_ok=True)
    return cfg


def test_launch_opens_when_healthy(tmp_path: Path, monkeypatch):
    """控制面已在运行：只打开带 token 的 URL，不 spawn serve。"""
    cfg = _cfg(tmp_path)
    (cfg.data_root / "token").write_text("tok123", encoding="utf-8")
    opened: list[str] = []
    spawned: list[Path] = []
    monkeypatch.setattr(client_launcher, "_healthy", lambda url, timeout=1.0: True)
    monkeypatch.setattr(platforms, "open_url", lambda url: opened.append(url))
    monkeypatch.setattr(client_launcher, "spawn_serve", lambda data_dir: spawned.append(data_dir))
    res = client_launcher.launch(cfg, url="http://127.0.0.1:8840")
    assert res["ok"] is True and res["started"] is False
    assert opened == ["http://127.0.0.1:8840/?token=tok123"]
    assert spawned == []


def test_launch_spawns_serve_and_waits(tmp_path: Path, monkeypatch):
    """未运行：先 setup（子进程）→ spawn serve → 等 /health 通过后打开带 token URL。"""
    cfg = _cfg(tmp_path)
    seq = iter([False, False, True])
    opened: list[str] = []
    ran: list[list[str]] = []
    spawned: list[Path] = []

    monkeypatch.setattr(client_launcher, "_healthy", lambda url, timeout=1.0: next(seq, True))
    monkeypatch.setattr(platforms, "open_url", lambda url: opened.append(url))

    def fake_run(cmd, **kw):
        ran.append(list(cmd))
        # setup 会在数据目录写 token
        (cfg.data_root / "token").write_text("t0k3n", encoding="utf-8")
        return _Proc()

    monkeypatch.setattr(client_launcher.subprocess, "run", fake_run)
    monkeypatch.setattr(client_launcher, "spawn_serve", lambda data_dir: (spawned.append(data_dir), _Proc())[1])
    res = client_launcher.launch(cfg, url="http://127.0.0.1:8840", wait_s=5, poll_s=0.0)
    assert res["ok"] is True and res["started"] is True
    assert spawned == [cfg.data_root]
    assert ran and "setup" in ran[0] and "--non-interactive" in ran[0]
    assert opened == ["http://127.0.0.1:8840/?token=t0k3n"]


def test_launch_failure_shows_dialog_returns_error(tmp_path: Path, monkeypatch):
    cfg = _cfg(tmp_path)
    dialogs: list[tuple[str, str]] = []
    opened: list[str] = []
    monkeypatch.setattr(client_launcher, "_healthy", lambda url, timeout=1.0: False)
    monkeypatch.setattr(platforms, "open_url", lambda url: opened.append(url))
    monkeypatch.setattr(platforms, "show_error_dialog", lambda t, m: dialogs.append((t, m)))
    monkeypatch.setattr(client_launcher.subprocess, "run", lambda cmd, **kw: _Proc())
    monkeypatch.setattr(client_launcher, "spawn_serve", lambda data_dir: _Proc(rc=1))  # 进程立刻退出
    res = client_launcher.launch(cfg, url="http://127.0.0.1:8840", wait_s=2, poll_s=0.0)
    assert res["ok"] is False and opened == []
    assert dialogs and "启动失败" in dialogs[0][0] and "desktop-serve.log" in dialogs[0][1]


def test_launch_spawn_error_shows_dialog(tmp_path: Path, monkeypatch):
    cfg = _cfg(tmp_path)
    dialogs: list[tuple[str, str]] = []
    monkeypatch.setattr(client_launcher, "_healthy", lambda url, timeout=1.0: False)
    monkeypatch.setattr(platforms, "show_error_dialog", lambda t, m: dialogs.append((t, m)))
    monkeypatch.setattr(client_launcher.subprocess, "run", lambda cmd, **kw: _Proc())

    def boom(data_dir):
        raise OSError("no exec")

    monkeypatch.setattr(client_launcher, "spawn_serve", boom)
    res = client_launcher.launch(cfg, wait_s=1, poll_s=0.0)
    assert res["ok"] is False and "无法启动控制面" in (res.get("error") or "")
    assert dialogs and "无法启动控制面" in dialogs[0][1]


def test_launch_no_browser_does_not_open(tmp_path: Path, monkeypatch):
    cfg = _cfg(tmp_path)
    opened: list[str] = []
    monkeypatch.setattr(client_launcher, "_healthy", lambda url, timeout=1.0: True)
    monkeypatch.setattr(platforms, "open_url", lambda url: opened.append(url))
    res = client_launcher.launch(cfg, open_browser=False)
    assert res["ok"] is True and opened == []


def test_serve_cmd_source_vs_frozen(monkeypatch):
    monkeypatch.delattr(client_launcher.platforms.sys, "frozen", raising=False)
    monkeypatch.delattr(client_launcher.platforms.sys, "_MEIPASS", raising=False)
    cmd = client_launcher._serve_cmd()
    assert "-m" in cmd and cmd[-1] == "serve"
    monkeypatch.setattr(client_launcher.platforms.sys, "_MEIPASS", "/tmp/meipass", raising=False)
    assert client_launcher._serve_cmd()[-1] == "serve" and "-m" not in client_launcher._serve_cmd()


def test_default_url_env(monkeypatch):
    monkeypatch.delenv("PHONECTL_URL", raising=False)
    monkeypatch.setenv("PHONECTL_HTTP_PORT", "19999")
    assert client_launcher.default_url() == "http://127.0.0.1:19999"
    monkeypatch.setenv("PHONECTL_URL", "http://127.0.0.1:8840/")
    assert client_launcher.default_url() == "http://127.0.0.1:8840/"


