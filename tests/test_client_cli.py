from __future__ import annotations

import json
from pathlib import Path

from phonectl import client_cmd, client_launcher, platforms
from phonectl.cli import main


def _data(tmp_path: Path, monkeypatch, *, token: str = "secret-token-1234") -> Path:
    # 测试要跟调用者 shell 环境无关：显式清掉可能被导出的 PHONECTL_* / DEEPSEEK_*
    for k in ("PHONECTL_HTTP_PORT", "PHONECTL_URL", "PHONECTL_TOKEN", "PHONECTL_OPEN_CMD",
              "PHONECTL_MCP_PORT", "PHONECTL_UPDATE_MANIFEST", "PHONECTL_LLM_API_KEY", "DEEPSEEK_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    d = tmp_path / "data"
    d.mkdir()
    if token:
        (d / "token").write_text(token, encoding="utf-8")
    monkeypatch.setenv("PHONECTL_DATA", str(d))
    monkeypatch.setenv("PHONECTL_WDA_URL", "http://127.0.0.1:9")
    return d


def test_client_status_json(tmp_path, monkeypatch, capsys):
    _data(tmp_path, monkeypatch)
    rc = main(["client", "status", "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    for k in ("version", "platform", "frozen", "data_root", "ok", "checks", "summary",
              "token_configured", "update", "llm"):
        assert k in out, k
    assert out["token_configured"] is True and out["frozen"] is False
    names = {c["name"] for c in out["checks"]}
    assert {"android_adb", "ffmpeg", "scrcpy_server", "client_mode"} <= names


def test_client_status_text(tmp_path, monkeypatch, capsys):
    _data(tmp_path, monkeypatch)
    rc = main(["client", "status"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "PhoneCtl" in out and "源码/仓库模式" in out
    assert "android_adb" in out and "Token: 已配置" in out


def test_client_doctor_rc_follows_required(tmp_path, monkeypatch, capsys):
    _data(tmp_path, monkeypatch)
    rc = main(["client", "doctor", "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True and any(c["name"] == "python" for c in out["checks"])

    from phonectl import doctor

    monkeypatch.setattr(doctor, "collect_checks", lambda *a, **k: {
        "ok": False, "checks": [{"name": "python", "ok": False, "required": True, "detail": "3.9",
                                 "hint": "", "supported": True, "label": "Python"}],
        "summary": {"missing": ["python"], "unsupported": []}})
    rc2 = main(["client", "doctor"])
    assert rc2 == 1
    assert "❌ python" in capsys.readouterr().out


def test_client_open_no_browser_masks_token(tmp_path, monkeypatch, capsys):
    _data(tmp_path, monkeypatch, token="secret-token-1234")
    opened: list[str] = []
    monkeypatch.setattr(platforms, "open_url", lambda url: opened.append(url))
    rc = main(["client", "open", "--no-browser"])
    assert rc == 0 and opened == []
    out = capsys.readouterr().out
    assert "secret-token-1234" not in out and "secr***" in out and "?token=" in out


def test_client_open_opens_browser(tmp_path, monkeypatch, capsys):
    _data(tmp_path, monkeypatch, token="tok-abcdef")
    opened: list[str] = []
    monkeypatch.setattr(platforms, "open_url", lambda url: opened.append(url))
    rc = main(["client", "open", "--json"])
    assert rc == 0
    assert opened == ["http://127.0.0.1:8840/?token=tok-abcdef"]
    out = json.loads(capsys.readouterr().out)
    assert out["opened"] is True and "tok-abcdef" not in json.dumps(out)


def test_client_stop_not_running_returns_1(tmp_path, monkeypatch, capsys):
    _data(tmp_path, monkeypatch)
    monkeypatch.setattr(platforms, "pids_on_port", lambda port: [])
    rc = main(["client", "stop"])
    assert rc == 1
    err = capsys.readouterr().err
    assert "没有在运行的控制面" in err and "8840" in err


def test_client_stop_kills_and_reports(tmp_path, monkeypatch, capsys):
    _data(tmp_path, monkeypatch)
    seq = iter([[4321], []])
    monkeypatch.setattr(platforms, "pids_on_port", lambda port: next(seq, []))
    monkeypatch.setattr(platforms, "kill_pid", lambda pid: True)
    rc = main(["client", "stop", "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True and out["killed"] == [4321] and out["remaining"] == []


def test_client_stop_fails_when_still_listening(tmp_path, monkeypatch, capsys):
    _data(tmp_path, monkeypatch)
    monkeypatch.setattr(platforms, "pids_on_port", lambda port: [4321])
    monkeypatch.setattr(platforms, "kill_pid", lambda pid: False)
    monkeypatch.setattr(client_cmd.time, "sleep", lambda s: None)
    rc = main(["client", "stop"])
    assert rc == 1
    assert "停止失败" in capsys.readouterr().err


def test_client_restart_spawns_and_waits(tmp_path, monkeypatch, capsys):
    _data(tmp_path, monkeypatch, token="tok-restart")
    monkeypatch.setattr(client_cmd, "cmd_stop", lambda cfg, wait_s=5.0: {"ok": True, "killed": [11], "remaining": []})
    monkeypatch.setattr(platforms, "pids_on_port", lambda port: [])

    class P:
        pid = 999

        def poll(self):
            return None

    spawned: list[Path] = []
    monkeypatch.setattr(client_launcher, "spawn_serve", lambda data_dir: (spawned.append(data_dir), P())[1])
    monkeypatch.setattr(client_launcher, "_healthy", lambda url, timeout=1.0: True)
    rc = main(["client", "restart", "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True and out["pid"] == 999 and spawned == [tmp_path / "data"]
    assert "tok-restart" not in json.dumps(out)


def test_client_restart_times_out(tmp_path, monkeypatch, capsys):
    _data(tmp_path, monkeypatch)
    monkeypatch.setenv("PHONECTL_URL", "http://127.0.0.1:9")  # 不碰本机真实 8840
    monkeypatch.setattr(client_launcher, "_healthy", lambda url, timeout=1.0: False)
    monkeypatch.setattr(client_cmd, "cmd_stop", lambda cfg, wait_s=5.0: {"ok": False, "killed": [], "remaining": []})
    monkeypatch.setattr(platforms, "pids_on_port", lambda port: [])

    class P:
        pid = 5

        def poll(self):
            return 1  # 进程立刻退出

    monkeypatch.setattr(client_launcher, "spawn_serve", lambda data_dir: P())
    rc = main(["client", "restart"])
    assert rc == 1
    assert "重启失败" in capsys.readouterr().err


def test_client_logs_tail_and_missing(tmp_path, monkeypatch, capsys):
    d = _data(tmp_path, monkeypatch)
    (d / "desktop-serve.log").write_text("\n".join(f"line{i}" for i in range(1, 11)), encoding="utf-8")
    rc = main(["client", "logs", "--lines", "3"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "line8" in out and "line10" in out and "line1\n" not in out

    (d / "desktop-serve.log").unlink()
    rc2 = main(["client", "logs"])
    assert rc2 == 1
    assert "no_log" in capsys.readouterr().err


def test_mask_token_helper():
    assert client_cmd.mask_token("http://127.0.0.1:8840/?token=abcdefgh") == "http://127.0.0.1:8840/?token=abcd***"
    assert client_cmd.mask_token("http://127.0.0.1:8840/?token=ab&x=1") == "http://127.0.0.1:8840/?token=***&x=1"
    assert client_cmd.mask_token("http://127.0.0.1:8840/") == "http://127.0.0.1:8840/"


def test_client_update_cli_check_download_and_apply_refusal(tmp_path, monkeypatch, capsys):
    import hashlib

    from phonectl import upgrade

    _data(tmp_path, monkeypatch)
    payload = b"cli-update-bytes" * 50
    art = tmp_path / "PhoneCtl-9.9.9.dmg"
    art.write_bytes(payload)
    manifest = {"latest": "9.9.9", "notes": "cli", "downloads": {upgrade.platform_key(): {
        "url": art.as_uri(), "sha256": hashlib.sha256(payload).hexdigest(), "size": len(payload)}}}
    mp = tmp_path / "m.json"
    mp.write_text(json.dumps(manifest), encoding="utf-8")

    rc = main(["client", "update", "--check", "--manifest", str(mp), "--json"])
    assert rc == 0
    chk = json.loads(capsys.readouterr().out)
    assert chk["update_available"] is True and chk["latest"] == "9.9.9"

    out_dir = tmp_path / "dl"
    rc2 = main(["client", "update", "--download", "--manifest", str(mp), "--out", str(out_dir), "--json"])
    assert rc2 == 0
    dl = json.loads(capsys.readouterr().out)
    assert Path(dl["path"]).parent == out_dir and Path(dl["path"]).read_bytes() == payload

    # 源码模式拒绝自替换（rc=2，不碰 hdiutil）
    rc3 = main(["client", "update", "--apply", "--manifest", str(mp), "--dmg", str(art)])
    assert rc3 == 2
    assert "仅打包后的 PhoneCtl 客户端" in capsys.readouterr().err

    # 无 manifest
    monkeypatch.delenv("PHONECTL_UPDATE_MANIFEST", raising=False)
    rc4 = main(["client", "update", "--check", "--json"])
    assert rc4 == 2
    assert json.loads(capsys.readouterr().out)["error"] == "no_manifest"


