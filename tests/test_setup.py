from __future__ import annotations

import json
import stat
from pathlib import Path

from phonectl.cli import main


def test_setup_check_only_does_not_write(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("PHONECTL_TOKEN", raising=False)
    monkeypatch.delenv("PHONECTL_VISION_URL", raising=False)
    monkeypatch.setenv("PHONECTL_WDA_URL", "http://127.0.0.1:9")
    d = tmp_path / "data-check"
    rc = main(["setup", "--non-interactive", "--check", "--data-dir", str(d), "--json"])
    assert rc == 0
    assert not d.exists()
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True and out["initialized"] is False
    names = {c["name"]: c for c in out["checks"]}
    assert names["python"]["ok"] is True and names["data_dir_writable"]["ok"] is True
    assert names["wda"]["ok"] is False and names["wda"]["required"] is False
    assert out["token"]["configured"] is False


def test_setup_init_token_and_idempotent(monkeypatch, tmp_path):
    monkeypatch.delenv("PHONECTL_TOKEN", raising=False)
    monkeypatch.setenv("PHONECTL_WDA_URL", "http://127.0.0.1:9")
    d = tmp_path / "data"
    rc = main(["setup", "--non-interactive", "--data-dir", str(d), "--token", "secret-tok-123"])
    assert rc == 0
    tok_file = d / "token"
    assert tok_file.read_text() == "secret-tok-123"
    assert stat.S_IMODE(tok_file.stat().st_mode) == 0o600
    for sub in ("runs", "templates", "profiles"):
        assert (d / sub).is_dir()
    setup = json.loads((d / "setup.json").read_text())
    assert setup["token_configured"] is True
    assert "secret-tok-123" not in (d / "setup.json").read_text()
    assert setup["initialized_at"] and setup["last_setup_at"]
    # 再次初始化不传 token：保留已有 token，不覆盖
    rc2 = main(["setup", "--non-interactive", "--data-dir", str(d), "--json"])
    assert rc2 == 0
    assert tok_file.read_text() == "secret-tok-123"
    setup2 = json.loads((d / "setup.json").read_text())
    assert setup2["initialized_at"] == setup["initialized_at"]


def test_setup_generates_token_when_missing(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("PHONECTL_TOKEN", raising=False)
    monkeypatch.setenv("PHONECTL_WDA_URL", "http://127.0.0.1:9")
    d = tmp_path / "auto"
    rc = main(["setup", "--non-interactive", "--data-dir", str(d), "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["token"]["configured"] is True and out["token"]["created"] is True
    assert out["token"]["source"] == "file" and out["token"]["length"] >= 16
    tok = (d / "token").read_text().strip()
    assert len(tok) >= 16 and tok.startswith(out["token"]["head"].rstrip("…"))


def test_setup_env_token_not_written(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("PHONECTL_TOKEN", "env-tok")
    monkeypatch.setenv("PHONECTL_WDA_URL", "http://127.0.0.1:9")
    d = tmp_path / "env"
    rc = main(["setup", "--non-interactive", "--data-dir", str(d), "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["token"]["source"] == "env" and out["token"]["configured"] is True
    assert not (d / "token").exists()


def test_setup_vision_probe_warning(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("PHONECTL_TOKEN", raising=False)
    monkeypatch.setenv("PHONECTL_WDA_URL", "http://127.0.0.1:9")
    d = tmp_path / "vis"
    rc = main(["setup", "--non-interactive", "--check", "--data-dir", str(d),
               "--vision-url", "http://127.0.0.1:9", "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    names = {c["name"]: c for c in out["checks"]}
    assert names["vision"]["ok"] is False and names["vision"]["required"] is False
    assert out["vision_url"] == "http://127.0.0.1:9"
