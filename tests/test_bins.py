from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from phonectl import bins

ROOT = Path(__file__).resolve().parents[1]


def _load_fetch_bins():
    import importlib.util

    p = ROOT / "packaging" / "desktop" / "fetch_bins.py"
    spec = importlib.util.spec_from_file_location("fetch_bins_mod", p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_ensure_bundled_path_prepends_meipass(tmp_path: Path, monkeypatch):
    meipass = tmp_path / "meipass"
    (meipass / "assets" / "bin").mkdir(parents=True)
    monkeypatch.setattr(sys, "_MEIPASS", str(meipass), raising=False)
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    bins.ensure_bundled_path()
    parts = os.environ["PATH"].split(os.pathsep)
    assert parts[0] == str(meipass / "assets" / "bin")
    # 幂等：再调不重复追加
    bins.ensure_bundled_path()
    assert os.environ["PATH"].split(os.pathsep).count(str(meipass / "assets" / "bin")) == 1


def test_ensure_bundled_path_noop_when_not_frozen(monkeypatch):
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    bins.ensure_bundled_path()
    assert os.environ["PATH"] == "/usr/bin:/bin"
    assert bins.bundled_bin_dir() is None


def test_resolve_prefers_bundled_over_path(tmp_path: Path, monkeypatch):
    meipass = tmp_path / "meipass"
    bdir = meipass / "assets" / "bin"
    bdir.mkdir(parents=True)
    name = "adb.exe" if sys.platform == "win32" else "adb"
    exe = bdir / name
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    sysbin = tmp_path / "sysbin"
    sysbin.mkdir()
    other = sysbin / name
    other.write_text("#!/bin/sh\n")
    other.chmod(0o755)
    monkeypatch.setattr(sys, "_MEIPASS", str(meipass), raising=False)
    monkeypatch.setenv("PATH", str(sysbin))
    assert bins.resolve("adb") == str(exe)
    assert bins.is_bundled(bins.resolve("adb")) is True
    # 内置目录里没有的（ffmpeg）回落 PATH（需要可执行位）
    ff = sysbin / ("ffmpeg.exe" if sys.platform == "win32" else "ffmpeg")
    ff.write_text("x")
    ff.chmod(0o755)
    assert bins.resolve("ffmpeg") == str(ff)
    assert bins.is_bundled(bins.resolve("ffmpeg")) is False


def test_fetch_bins_verify_hash_mismatch(tmp_path: Path):
    fb = _load_fetch_bins()
    lockpath = tmp_path / "lock.json"
    lock = {
        "version": 1,
        "assets": [
            {
                "name": "adb",
                "platform": "darwin-arm64",
                "kind": "archive",
                "url": "https://example.invalid/x.zip",
                "files": [{"path": "adb", "member": "platform-tools/adb",
                           "sha256": "0" * 64, "exec": True}],
            },
            {"name": "other", "platform": "windows-x86_64", "kind": "archive",
             "url": "https://example.invalid/y.zip", "files": [{"path": "adb.exe", "sha256": "1" * 64}]},
        ],
    }
    lockpath.write_text(json.dumps(lock), encoding="utf-8")
    repo = tmp_path / "repo"
    d = repo / "third_party" / "bin" / "darwin-arm64"
    d.mkdir(parents=True)
    (d / "adb").write_bytes(b"not-the-right-bytes")
    problems = fb.verify(repo, "darwin-arm64", lock=lock)
    assert problems and "sha256 mismatch" in problems[0] and "adb" in problems[0]
    # 没文件 → 报缺少 + 提示 --fetch
    problems2 = fb.verify(repo, "darwin-arm64", lock={"assets": [
        {"name": "adb", "platform": "darwin-arm64", "kind": "archive", "url": "u",
         "files": [{"path": "ffmpeg", "sha256": "2" * 64}]}]})
    assert any("缺少" in p and "--fetch" in p for p in problems2)


def test_fetch_bins_skips_other_platforms(tmp_path: Path):
    fb = _load_fetch_bins()
    lock = {"assets": [
        {"name": "winonly", "platform": "windows-x86_64", "kind": "archive", "url": "https://example.invalid/z.zip",
         "files": [{"path": "adb.exe", "sha256": "1" * 64}]}]}
    # darwin 平台没有条目 → 明确报「没有平台条目」，不会去碰 windows 的文件
    problems = fb.verify(tmp_path, "darwin-arm64", lock=lock)
    assert problems and "darwin-arm64" in problems[0] and "没有平台" in problems[0]


def test_fetch_bins_fetch_archive_extracts_whitelist_and_checks_sha(tmp_path: Path):
    fb = _load_fetch_bins()
    # 造一个真实 zip 当远端归档，用 file:// 让 urllib 直接读
    payload = tmp_path / "payload"
    (payload / "platform-tools").mkdir(parents=True)
    adb_bytes = b"#!/bin/sh\necho adb\n"
    (payload / "platform-tools" / "adb").write_bytes(adb_bytes)
    (payload / "platform-tools" / "NOTICE.txt").write_text("notice", encoding="utf-8")
    (payload / "platform-tools" / "fastboot").write_bytes(b"should-not-be-extracted")
    zip_path = tmp_path / "platform-tools-test.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        for f in (payload / "platform-tools").iterdir():
            zf.write(f, arcname=f"platform-tools/{f.name}")
    sha = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    lock = {"assets": [{
        "name": "adb", "platform": "darwin-arm64", "kind": "archive",
        "url": zip_path.as_uri(), "archive_sha256": sha,
        "files": [
            {"path": "adb", "member": "platform-tools/adb",
             "sha256": hashlib.sha256(adb_bytes).hexdigest(), "exec": True},
            {"path": "NOTICE.txt", "member": "platform-tools/NOTICE.txt"},
        ],
    }]}
    repo = tmp_path / "repo"
    out = fb.fetch(repo, "darwin-arm64", lock=lock, cache=tmp_path / "cache")
    assert out, "fetch 应返回消息"
    base = repo / "third_party" / "bin" / "darwin-arm64"
    assert (base / "adb").read_bytes() == adb_bytes
    assert os.access(base / "adb", os.X_OK)
    assert (base / "NOTICE.txt").read_text() == "notice"
    assert not (base / "fastboot").exists()  # 白名单之外的文件不解出来
    assert fb.verify(repo, "darwin-arm64", lock=lock) == []

    # 篡改归档 sha → 抛错并删缓存
    bad_lock = json.loads(json.dumps(lock))
    bad_lock["assets"][0]["archive_sha256"] = "f" * 64
    with pytest.raises(RuntimeError) as e:
        fb.fetch(tmp_path / "repo2", "darwin-arm64", lock=bad_lock, cache=tmp_path / "cache2")
    assert "sha256 mismatch" in str(e.value)


def test_real_repo_bins_verify_ok():
    """仓库当前平台的 third_party/bin/<platform>/ 应齐备（未 fetch 过则 skip）。"""
    fb = _load_fetch_bins()
    import platform as _p

    mach = (_p.machine() or "").lower()
    sysname = {"darwin": "darwin", "win32": "windows", "linux": "linux"}.get(sys.platform, sys.platform)
    plat = f"{sysname}-{mach}"
    if not (ROOT / "third_party" / "bin" / plat).is_dir():
        pytest.skip(f"third_party/bin/{plat} 未 fetch")
    assert fb.verify(ROOT, plat) == []


def test_bundled_ffmpeg_has_h264_and_mjpeg():
    """仓库内置（自建 LGPL）ffmpeg 必须能解 h264、编 mjpeg（投屏管道依赖）。"""
    import platform as _p

    mach = (_p.machine() or "").lower()
    sysname = {"darwin": "darwin", "win32": "windows", "linux": "linux"}.get(sys.platform, sys.platform)
    exe = ROOT / "third_party" / "bin" / f"{sysname}-{mach}" / ("ffmpeg.exe" if sys.platform == "win32" else "ffmpeg")
    if not exe.is_file():
        pytest.skip("当前平台没有内置 ffmpeg（未 fetch）")
    enc = subprocess.run([str(exe), "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=30)
    dec = subprocess.run([str(exe), "-hide_banner", "-decoders"], capture_output=True, text=True, timeout=30)
    assert "mjpeg" in enc.stdout
    assert "h264" in dec.stdout


def test_bundled_ffmpeg_pipe_roundtrip(tmp_path: Path):
    """用生产同款参数跑管道：raw H.264 in → MJPEG out（有系统 ffmpeg 造样本才跑）。"""
    import platform as _p

    sysff = shutil.which("ffmpeg")
    if not sysff:
        pytest.skip("没有系统 ffmpeg 造 H.264 样本")
    mach = (_p.machine() or "").lower()
    sysname = {"darwin": "darwin", "win32": "windows", "linux": "linux"}.get(sys.platform, sys.platform)
    exe = ROOT / "third_party" / "bin" / f"{sysname}-{mach}" / ("ffmpeg.exe" if sys.platform == "win32" else "ffmpeg")
    if not exe.is_file():
        pytest.skip("当前平台没有内置 ffmpeg（未 fetch）")
    h264 = tmp_path / "t.h264"
    r = subprocess.run([sysff, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                        "testsrc=size=160x120:rate=5", "-frames:v", "5", "-c:v", "libx264",
                        "-pix_fmt", "yuv420p", "-f", "h264", str(h264), "-y"], capture_output=True, text=True, timeout=60)
    if r.returncode != 0 or not h264.is_file():
        pytest.skip("系统 ffmpeg 缺 libx264 编码器")
    from phonectl.devices.adb_stream import FFMPEG_IN_ARGS, FFMPEG_OUT_ARGS

    out = subprocess.run(
        [str(exe), "-hide_banner", "-loglevel", "error", *FFMPEG_IN_ARGS, "-f", "h264", "-i", "pipe:0", *FFMPEG_OUT_ARGS],
        input=h264.read_bytes(), capture_output=True, timeout=60,
    )
    assert out.returncode == 0, out.stderr.decode("utf-8", "replace")[-300:]
    assert out.stdout.count(b"\xff\xd8") >= 5 and out.stdout.count(b"\xff\xd9") >= 5


def test_lock_contains_node_bundled_asset():
    lock = json.loads((ROOT / "packaging" / "desktop" / "bins.lock.json").read_text(encoding="utf-8"))
    assets = [a for a in lock["assets"] if a.get("name") == "node" and a.get("platform") == "darwin-arm64"]
    assert len(assets) == 1
    a = assets[0]
    assert a["license"] == "MIT" and "nodejs.org/dist/v24.22.3" in a["url"]
    files = {f["path"]: f for f in a["files"]}
    assert files["node"]["member"] == "node-v24.22.3-darwin-arm64/bin/node" and files["node"]["exec"] is True
    assert "LICENSE.node.txt" in files
    assert len(files["node"]["sha256"]) == 64 and len(a["archive_sha256"]) == 64


def test_fetch_bins_tar_gz_whitelist(tmp_path: Path):
    """tar.gz 归档也按 files[].member 白名单取文件（Node.js 官方包是 tar.gz）。"""
    import tarfile

    fb = _load_fetch_bins()
    repo = tmp_path / "repo"
    src = tmp_path / "src" / "pkg-1.0" / "bin"
    src.mkdir(parents=True)
    tool = src / "tool"
    tool.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
    tool.chmod(0o755)
    (src.parent / "LICENSE").write_text("MIT", encoding="utf-8")
    (src.parent / "extra-secret.txt").write_text("should-not-be-copied", encoding="utf-8")
    arc = tmp_path / "pkg.tar.gz"
    with tarfile.open(arc, "w:gz") as tf:
        tf.add(src.parent, arcname="pkg-1.0")
    lock = {"version": 1, "assets": [{
        "name": "tool", "platform": "darwin-arm64", "kind": "archive", "url": arc.as_uri(),
        "archive_sha256": hashlib.sha256(arc.read_bytes()).hexdigest(),
        "files": [
            {"path": "tool", "member": "pkg-1.0/bin/tool", "sha256": hashlib.sha256(tool.read_bytes()).hexdigest(), "exec": True},
            {"path": "LICENSE.txt", "member": "pkg-1.0/LICENSE", "sha256": hashlib.sha256(b"MIT").hexdigest()},
        ],
    }]}
    msgs = fb.fetch(repo, "darwin-arm64", lock=lock, cache=tmp_path / "cache")
    out = repo / "third_party" / "bin" / "darwin-arm64"
    assert (out / "tool").is_file() and os.access(out / "tool", os.X_OK)
    assert (out / "LICENSE.txt").read_text(encoding="utf-8") == "MIT"
    assert not (out / "extra-secret.txt").exists()  # 白名单之外不解出来
    assert fb.verify(repo, "darwin-arm64", lock=lock) == []
    assert any("写出" in m for m in msgs)


def test_fetch_bins_tar_missing_member_raises(tmp_path: Path):
    import tarfile

    fb = _load_fetch_bins()
    repo = tmp_path / "repo"
    (tmp_path / "x").mkdir()
    (tmp_path / "x" / "a").write_text("a", encoding="utf-8")
    arc = tmp_path / "a.tar.gz"
    with tarfile.open(arc, "w:gz") as tf:
        tf.add(tmp_path / "x" / "a", arcname="a")
    lock = {"version": 1, "assets": [{
        "name": "tool", "platform": "darwin-arm64", "kind": "archive", "url": arc.as_uri(),
        "files": [{"path": "tool", "member": "nope/tool"}],
    }]}
    with pytest.raises(RuntimeError) as e:
        fb.fetch(repo, "darwin-arm64", lock=lock, cache=tmp_path / "cache")
    assert "归档里没有 nope/tool" in str(e.value)

def test_bins_lock_has_yolox_model_file_asset():
    """bins.lock.json 里 yolox_tiny 是 kind=file 的单文件资产（内置视觉服务检测模型，sha256 锁定）。"""
    import json
    from pathlib import Path

    lock = json.loads((Path(__file__).resolve().parents[1] / "packaging" / "desktop" / "bins.lock.json").read_text(encoding="utf-8"))
    names = {a["name"] for a in lock["assets"]}
    assert {"adb", "ffmpeg", "node", "yolox_tiny"} <= names
    a = [x for x in lock["assets"] if x["name"] == "yolox_tiny"][0]
    assert a["kind"] == "file" and a["platform"] == "darwin-arm64"
    f = a["files"][0]
    assert f["path"] == "models/yolox_tiny.onnx" and len(f["sha256"]) == 64
    # fetch_bins 支持 kind=file
    fb = (Path(__file__).resolve().parents[1] / "packaging" / "desktop" / "fetch_bins.py").read_text(encoding="utf-8")
    assert 'kind == "file"' in fb and "def _fetch_file(" in fb
