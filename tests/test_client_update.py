from __future__ import annotations

import hashlib
import http.server
import json
import sys
import socketserver
import threading
from pathlib import Path

import pytest

from phonectl import client_update as cu
from phonectl import upgrade


needs_mac = pytest.mark.skipif(sys.platform != "darwin", reason="apply_update 仅支持 macOS")


def _manifest(tmp_path: Path, payload: bytes, *, latest: str = "9.9.9", name: str = "PhoneCtl-9.9.9.dmg",
              sha: str | None = None, size: int | None = None, url: str | None = None) -> tuple[Path, dict]:
    art_path = tmp_path / name
    art_path.write_bytes(payload)
    art = {
        "url": url if url is not None else art_path.as_uri(),
        "sha256": sha if sha is not None else hashlib.sha256(payload).hexdigest(),
        "size": size if size is not None else len(payload),
    }
    m = {"latest": latest, "notes": "测试更新", "downloads": {upgrade.platform_key(): art}}
    mp = tmp_path / "manifest.json"
    mp.write_text(json.dumps(m), encoding="utf-8")
    return mp, art


# ---------------------------------------------------------------- check
def test_check_reports_update_and_artifact(tmp_path: Path):
    mp, _ = _manifest(tmp_path, b"payload")
    res = cu.check(str(mp))
    assert res["update_available"] is True and res["latest"] == "9.9.9"
    assert res["artifact"]["sha256"] and res["artifact"]["url"].startswith("file://")


def test_check_up_to_date(tmp_path: Path):
    mp, _ = _manifest(tmp_path, b"payload", latest="0.0.1")
    res = cu.check(str(mp))
    assert res["update_available"] is False and res["up_to_date"] is True


def test_check_no_manifest(monkeypatch):
    monkeypatch.delenv("PHONECTL_UPDATE_MANIFEST", raising=False)
    with pytest.raises(cu.UpdateError) as e:
        cu.check()
    assert e.value.code == "no_manifest"


def test_check_missing_file(tmp_path: Path):
    with pytest.raises(cu.UpdateError) as e:
        cu.check(str(tmp_path / "nope.json"))
    assert e.value.code == "manifest_not_found"


# ---------------------------------------------------------------- download
def test_download_file_url_ok(tmp_path: Path):
    payload = b"dmg-bytes" * 1000
    _, art = _manifest(tmp_path, payload)
    out = tmp_path / "out"
    dl = cu.download(art, out)
    assert dl["ok"] is True and dl["size"] == len(payload) and dl["sha256"] == hashlib.sha256(payload).hexdigest()
    dest = Path(dl["path"])
    assert dest.is_file() and dest.read_bytes() == payload and dest.parent == out
    assert not list(out.glob(".*.part"))  # 临时文件已清理


def test_download_sha256_mismatch_deletes_partial(tmp_path: Path):
    _, art = _manifest(tmp_path, b"payload", sha="0" * 64)
    out = tmp_path / "out"
    with pytest.raises(cu.UpdateError) as e:
        cu.download(art, out)
    assert e.value.code == "sha256_mismatch"
    assert not (out / "PhoneCtl-9.9.9.dmg").exists()
    assert not list(out.glob(".*.part"))


def test_download_size_mismatch(tmp_path: Path):
    _, art = _manifest(tmp_path, b"payload", size=999999)
    with pytest.raises(cu.UpdateError) as e:
        cu.download(art, tmp_path / "out")
    assert e.value.code == "size_mismatch"


def test_download_no_artifact():
    with pytest.raises(cu.UpdateError) as e:
        cu.download({}, "/tmp")
    assert e.value.code == "no_artifact"


def test_download_relative_url_against_base(tmp_path: Path):
    payload = b"rel-payload"
    mp, _ = _manifest(tmp_path, payload)
    m = json.loads(mp.read_text(encoding="utf-8"))
    m["downloads"][upgrade.platform_key()]["url"] = "PhoneCtl-9.9.9.dmg"
    res = cu.check(str(mp)) if False else None  # noqa: F841
    # upgrade.check_update 返回的 artifact.url 仍是相对路径；download 用 base=manifest 文件路径解析
    chk = cu.check(str(mp), ) if False else None  # noqa: F841
    art = {"url": "PhoneCtl-9.9.9.dmg", "sha256": hashlib.sha256(payload).hexdigest(), "size": len(payload)}
    dl = cu.download(art, tmp_path / "out2", base=str(mp))
    assert dl["ok"] is True and Path(dl["path"]).read_bytes() == payload


def test_download_over_http(tmp_path: Path):
    payload = b"http-payload-" * 500
    served = tmp_path / "srv"
    served.mkdir()
    (served / "PhoneCtl-9.9.9.dmg").write_bytes(payload)

    class H(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=str(served), **kw)

        def log_message(self, *a):  # 静音
            pass

    with socketserver.TCPServer(("127.0.0.1", 0), H) as httpd:
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            art = {"url": f"http://127.0.0.1:{port}/PhoneCtl-9.9.9.dmg",
                   "sha256": hashlib.sha256(payload).hexdigest(), "size": len(payload)}
            seen: list[tuple[int, int | None]] = []
            dl = cu.download(art, tmp_path / "outh", progress=lambda g, t2: seen.append((g, t2)))
        finally:
            httpd.shutdown()
    assert dl["ok"] is True and Path(dl["path"]).read_bytes() == payload
    assert seen and seen[-1][0] == len(payload)


def test_download_network_error_raises(monkeypatch):
    art = {"url": "http://127.0.0.1:9/x.dmg", "sha256": "", "size": None}
    monkeypatch.setattr(cu.time, "sleep", lambda s: None)
    with pytest.raises(cu.UpdateError) as e:
        cu.download(art, "/tmp", timeout=0.5, retries=1)
    assert e.value.code == "download_failed"


# ---------------------------------------------------------------- handoff script
@needs_mac
def test_handoff_script_contents(tmp_path: Path):
    s = cu.handoff_script(target_app=Path("/Applications/PhoneCtl.app"),
                          new_app=Path("/Volumes/x/PhoneCtl.app"), mount=Path("/tmp/mnt"),
                          wait_pids=[123, 456], data_dir=tmp_path, open_after=True)
    assert "while kill -0 \"$pid\"" in s and "for pid in 123 456" in s
    assert "ditto \"$NEW\" \"$TARGET\"" in s and "xattr -dr com.apple.quarantine" in s
    assert "mv \"$TARGET\" \"$TARGET.old\"" in s and "rollback" in s
    assert "hdiutil detach" in s and "open \"$TARGET\"" in s
    assert "'/Applications/PhoneCtl.app'" in s and str(tmp_path) in s
    s2 = cu.handoff_script(target_app=Path("/Applications/PhoneCtl.app"), new_app=Path("/n"), mount=Path("/m"),
                           wait_pids=[], data_dir=tmp_path, open_after=False)
    assert "999999999" in s2 and "open \"$TARGET\"" not in s2


# ---------------------------------------------------------------- apply_update（fake runner）
class FakeRunner:
    """模拟 hdiutil / codesign；attach 时在挂载点造假 app。"""

    def __init__(self, *, attach_rc: int = 0, verify_rc: int = 0, new_ident: str = "com.phonectl.desktop",
                 new_team: str = "not set", cur_ident: str = "com.phonectl.desktop", cur_team: str = "not set",
                 new_sig: str = "adhoc"):
        self.attach_rc = attach_rc
        self.verify_rc = verify_rc
        self.new_ident, self.new_team, self.new_sig = new_ident, new_team, new_sig
        self.cur_ident, self.cur_team = cur_ident, cur_team
        self.calls: list[list[str]] = []
        self.current = Path("/fake/current/PhoneCtl.app")

    def __call__(self, cmd, **kw):
        self.calls.append(list(cmd))

        class R:
            returncode = 0
            stdout = ""
            stderr = ""

        r = R()
        if cmd[0] == "hdiutil" and cmd[1] == "attach":
            r.returncode = self.attach_rc
            if self.attach_rc == 0:
                mp = Path(cmd[cmd.index("-mountpoint") + 1])
                app = mp / "PhoneCtl.app"
                (app / "Contents" / "MacOS").mkdir(parents=True, exist_ok=True)
                (app / "Contents" / "Info.plist").write_text("<plist/>", encoding="utf-8")
            return r
        if cmd[0] == "hdiutil" and cmd[1] == "detach":
            return r
        if cmd[0] == "codesign" and "--verify" in cmd:
            r.returncode = self.verify_rc
            r.stderr = "" if self.verify_rc == 0 else "code object is not signed at all"
            return r
        if cmd[0] == "codesign" and "-dv" in cmd:
            target = str(cmd[-1])
            is_cur = target == str(self.current)
            ident = self.cur_ident if is_cur else self.new_ident
            team = self.cur_team if is_cur else self.new_team
            sig = "adhoc" if not is_cur else "adhoc"
            r.stderr = (f"Executable={target}/Contents/MacOS/x\nIdentifier={ident}\n"
                        f"Signature={self.new_sig if not is_cur else sig}\nTeamIdentifier={team}\n")
            return r
        return r


def _prep(tmp_path: Path):
    dmg = tmp_path / "PhoneCtl-9.9.9.dmg"
    dmg.write_bytes(b"fake-dmg")
    cur = tmp_path / "cur" / "PhoneCtl.app"
    (cur / "Contents").mkdir(parents=True)
    (cur / "Contents" / "marker.txt").write_text("old", encoding="utf-8")
    target_dir = tmp_path / "Applications"
    target_dir.mkdir()
    old_app = target_dir / "PhoneCtl.app"
    (old_app / "Contents").mkdir(parents=True)
    (old_app / "Contents" / "old.txt").write_text("OLD-APP", encoding="utf-8")
    data = tmp_path / "data"
    data.mkdir()
    return dmg, cur, target_dir, old_app, data


@needs_mac
def test_apply_update_success_flow(tmp_path: Path):
    dmg, cur, target_dir, old_app, data = _prep(tmp_path)
    fr = FakeRunner()
    fr.current = cur
    spawned: list[list[str]] = []

    class P:
        pid = 777

    res = cu.apply_update(dmg, data_dir=data, current_app=cur, target_dir=target_dir, runner=fr,
                          spawn=lambda cmd: (spawned.append(cmd), P())[1], wait_pids=[4242])
    assert res["ok"] is True and res["target"] == str(target_dir / "PhoneCtl.app")
    assert res["pid"] == 777 and res["codesign"]["identifier"] == "com.phonectl.desktop"
    assert any("跳过 Team 校验" in w for w in res["warnings"])
    # 顺序：attach → verify → dv(new) → dv(cur)
    kinds = [(c[0], c[1]) for c in fr.calls]
    assert ("hdiutil", "attach") in kinds and ("codesign", "--verify") in kinds
    assert not any(c[0] == "hdiutil" and c[1] == "detach" for c in fr.calls)  # 成功路径由交接脚本 detach
    # 脚本已生成、可执行、包含目标路径与等待 pid；未动旧 app（替换由脚本做）
    script = Path(res["script"])
    assert script.is_file() and (script.stat().st_mode & 0o111)
    text = script.read_text(encoding="utf-8")
    assert str(target_dir / "PhoneCtl.app") in text and "4242" in text and "ditto" in text
    assert spawned == [["/bin/sh", str(script)]]
    assert (old_app / "Contents" / "old.txt").read_text(encoding="utf-8") == "OLD-APP"


@needs_mac
def test_apply_update_signature_invalid_aborts_without_script(tmp_path: Path):
    dmg, cur, target_dir, old_app, data = _prep(tmp_path)
    fr = FakeRunner(verify_rc=1)
    fr.current = cur
    spawned: list = []
    with pytest.raises(cu.UpdateError) as e:
        cu.apply_update(dmg, data_dir=data, current_app=cur, target_dir=target_dir, runner=fr,
                        spawn=lambda cmd: spawned.append(cmd), wait_pids=[])
    assert e.value.code == "signature_invalid"
    assert spawned == [] and not (data / cu.HANDOFF_SCRIPT).exists()
    assert any(c[0] == "hdiutil" and c[1] == "detach" for c in fr.calls)  # 失败要 detach
    assert (old_app / "Contents" / "old.txt").read_text(encoding="utf-8") == "OLD-APP"


@needs_mac
def test_apply_update_identifier_mismatch(tmp_path: Path):
    dmg, cur, target_dir, _, data = _prep(tmp_path)
    fr = FakeRunner(new_ident="com.evil.app")
    fr.current = cur
    with pytest.raises(cu.UpdateError) as e:
        cu.apply_update(dmg, data_dir=data, current_app=cur, target_dir=target_dir, runner=fr,
                        spawn=lambda cmd: None, wait_pids=[])
    assert e.value.code == "identifier_mismatch"
    assert not (data / cu.HANDOFF_SCRIPT).exists()


@needs_mac
def test_apply_update_team_mismatch(tmp_path: Path):
    dmg, cur, target_dir, _, data = _prep(tmp_path)
    fr = FakeRunner(new_team="TEAMAAA", cur_team="TEAMBBB")
    fr.current = cur
    with pytest.raises(cu.UpdateError) as e:
        cu.apply_update(dmg, data_dir=data, current_app=cur, target_dir=target_dir, runner=fr,
                        spawn=lambda cmd: None, wait_pids=[])
    assert e.value.code == "team_mismatch"


@needs_mac
def test_apply_update_attach_failed(tmp_path: Path):
    dmg, cur, target_dir, _, data = _prep(tmp_path)
    fr = FakeRunner(attach_rc=1)
    fr.current = cur
    with pytest.raises(cu.UpdateError) as e:
        cu.apply_update(dmg, data_dir=data, current_app=cur, target_dir=target_dir, runner=fr,
                        spawn=lambda cmd: None, wait_pids=[])
    assert e.value.code == "attach_failed"
    assert not (data / cu.HANDOFF_SCRIPT).exists()


@needs_mac
def test_apply_update_no_app_in_dmg(tmp_path: Path):
    dmg, cur, target_dir, _, data = _prep(tmp_path)

    class R:
        returncode = 0
        stdout = ""
        stderr = ""

    def runner(cmd, **kw):
        if cmd[0] == "hdiutil" and cmd[1] == "attach":
            return R()  # 不造 app
        return R()

    with pytest.raises(cu.UpdateError) as e:
        cu.apply_update(dmg, data_dir=data, current_app=cur, target_dir=target_dir, runner=runner,
                        spawn=lambda cmd: None, wait_pids=[])
    assert e.value.code == "no_app_in_dmg"


@needs_mac
def test_apply_update_missing_dmg(tmp_path: Path):
    with pytest.raises(cu.UpdateError) as e:
        cu.apply_update(tmp_path / "nope.dmg", data_dir=tmp_path, wait_pids=[])
    assert e.value.code == "dmg_not_found"


@needs_mac
def test_apply_update_target_not_writable(tmp_path: Path, monkeypatch):
    dmg, cur, _, _, data = _prep(tmp_path)
    fr = FakeRunner()
    fr.current = cur
    monkeypatch.setattr(cu, "_writable_target_dir", lambda preferred: None)
    with pytest.raises(cu.UpdateError) as e:
        cu.apply_update(dmg, data_dir=data, current_app=cur, target_dir=tmp_path, runner=fr,
                        spawn=lambda cmd: None, wait_pids=[])
    assert e.value.code == "target_not_writable"


def test_codesign_info_parses_dv_output():
    class R:
        returncode = 0
        stdout = ""
        stderr = ("Executable=/x/PhoneCtl.app/Contents/MacOS/phone-ctl-launcher\nIdentifier=com.phonectl.desktop\n"
                  "Signature=adhoc\nTeamIdentifier=not set\n")

    info = cu.codesign_info(lambda cmd, **kw: R(), Path("/x/PhoneCtl.app"))
    assert info == {"identifier": "com.phonectl.desktop", "team": "", "signature": "adhoc"}

    class R2(R):
        stderr = "Identifier=com.phonectl.desktop\nSignature=Developer ID Application\nTeamIdentifier=ABCDE12345\n"

    info2 = cu.codesign_info(lambda cmd, **kw: R2(), Path("/x/PhoneCtl.app"))
    assert info2["team"] == "ABCDE12345"


def test_codesign_info_failure():
    class R:
        returncode = 1
        stdout = ""
        stderr = "code object is not signed at all"

    with pytest.raises(cu.UpdateError) as e:
        cu.codesign_info(lambda cmd, **kw: R(), Path("/x/PhoneCtl.app"))
    assert e.value.code == "signature_invalid"
