#!/usr/bin/env python3
"""内置二进制资产（adb / ffmpeg / node）的锁定、下载与校验。

用法：
  python3 packaging/desktop/fetch_bins.py --verify            # 只校验 third_party/bin/<platform>/ 是否齐备
  python3 packaging/desktop/fetch_bins.py --fetch             # 下载+校验+解包（build 类型调 tools/build-ffmpeg-macos.sh）
  python3 packaging/desktop/fetch_bins.py --verify --platform windows-x86_64
  python3 packaging/desktop/fetch_bins.py --verify --json

规则：
- 资产清单在 `packaging/desktop/bins.lock.json`；文件落到 `third_party/bin/<platform>/`（不入 git，见 .gitignore）。
- 校验失败/缺件 → 非 0 退出码 + 明确提示，不静默降级（打包时缺二进制必须失败）。
- zip / tar.gz 都只按 `files[].member` 白名单取文件，不整包解到仓库里。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

REPO_DEFAULT = Path(__file__).resolve().parents[2]
LOCK_PATH = Path(__file__).resolve().with_name("bins.lock.json")
CACHE_DIR = Path.home() / ".cache" / "phonectl" / "bins"


def load_lock(path: Path | None = None) -> dict[str, Any]:
    p = Path(path or LOCK_PATH)
    return json.loads(p.read_text(encoding="utf-8"))


def bin_dir(repo: str | Path, platform: str) -> Path:
    return Path(repo) / "third_party" / "bin" / platform


def _assets_for(lock: dict[str, Any], platform: str) -> list[dict[str, Any]]:
    return [a for a in lock.get("assets", []) if a.get("platform") == platform]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify(repo: str | Path, platform: str, *, lock: dict[str, Any] | None = None) -> list[str]:
    """返回问题列表（空 = 齐备）。只读，不下载。"""
    lk = lock or load_lock()
    base = bin_dir(repo, platform)
    problems: list[str] = []
    assets = _assets_for(lk, platform)
    if not assets:
        return [f"bins.lock.json 里没有平台 {platform} 的资产条目"]
    for a in assets:
        name = a.get("name", "?")
        enforce = bool(a.get("enforce_sha256", True))
        for f in a.get("files", []):
            dest = base / f["path"]
            if not dest.is_file():
                problems.append(f"{name}: 缺少 {dest.relative_to(Path(repo))}（执行 fetch_bins.py --fetch）")
                continue
            if not enforce:
                continue
            want = (f.get("sha256") or "").strip()
            if want and sha256_file(dest) != want:
                problems.append(f"{name}: sha256 mismatch for {f['path']}（期望 {want[:12]}…，删掉该文件后重新 --fetch）")
    return problems


def _download(url: str, dest: Path, *, timeout: float = 120.0) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    with urllib.request.urlopen(url, timeout=timeout) as resp, open(part, "wb") as out:
        while True:
            buf = resp.read(1 << 18)
            if not buf:
                break
            out.write(buf)
    part.replace(dest)


def _fetch_archive(repo: Path, asset: dict[str, Any], base: Path, *, cache: Path | None = None) -> list[str]:
    msgs: list[str] = []
    url = asset["url"]
    cache_dir = cache or CACHE_DIR
    cache_dir.mkdir(parents=True, exist_ok=True)
    archive = cache_dir / Path(url).name
    want = (asset.get("archive_sha256") or "").strip()
    if archive.is_file() and (not want or sha256_file(archive) == want):
        msgs.append(f"{asset['name']}: 复用缓存 {archive}")
    else:
        msgs.append(f"{asset['name']}: 下载 {url}")
        _download(url, archive)
    if want:
        got = sha256_file(archive)
        if got != want:
            archive.unlink(missing_ok=True)
            raise RuntimeError(f"{asset['name']}: 归档 sha256 mismatch（期望 {want}，实际 {got}）")
    if zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as zf:
            names = set(zf.namelist())
            for f in asset.get("files", []):
                member = f.get("member") or f["path"]
                if member not in names:
                    raise RuntimeError(f"{asset['name']}: 归档里没有 {member}（检查 bins.lock.json）")
                dest = base / f["path"]
                dest.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(member) as src, open(dest, "wb") as out:
                    shutil.copyfileobj(src, out)
                if f.get("exec"):
                    dest.chmod(0o755)
                msgs.append(f"{asset['name']}: 写出 {dest.relative_to(repo)}")
        return msgs
    # tar.gz / tar.xz（如 Node.js 官方发行包）
    with tarfile.open(archive, "r:*") as tf:
        by_name = {m.name: m for m in tf.getmembers()}
        for f in asset.get("files", []):
            member = f.get("member") or f["path"]
            m = by_name.get(member)
            if m is None or not m.isfile():
                raise RuntimeError(f"{asset['name']}: 归档里没有 {member}（检查 bins.lock.json）")
            dest = base / f["path"]
            dest.parent.mkdir(parents=True, exist_ok=True)
            src = tf.extractfile(m)
            if src is None:
                raise RuntimeError(f"{asset['name']}: 无法读取 {member}")
            with src, open(dest, "wb") as out:
                shutil.copyfileobj(src, out)
            if f.get("exec"):
                dest.chmod(0o755)
            msgs.append(f"{asset['name']}: 写出 {dest.relative_to(repo)}")
    return msgs


def _fetch_build(repo: Path, asset: dict[str, Any], base: Path, *, cache: Path | None = None) -> list[str]:
    script = repo / asset.get("build_script", "")
    if not script.is_file():
        raise RuntimeError(f"{asset['name']}: 缺少构建脚本 {script}")
    cache_dir = cache or CACHE_DIR
    cache_dir.mkdir(parents=True, exist_ok=True)
    archive = cache_dir / Path(asset["url"]).name
    want = (asset.get("archive_sha256") or "").strip()
    if not archive.is_file() or (want and sha256_file(archive) != want):
        _download(asset["url"], archive)
        if want and sha256_file(archive) != want:
            archive.unlink(missing_ok=True)
            raise RuntimeError(f"{asset['name']}: 源码归档 sha256 mismatch")
    cmd = ["bash", str(script), "--src-archive", str(archive), "--out-dir", str(base)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
    if r.returncode != 0:
        raise RuntimeError(f"{asset['name']}: 构建失败 rc={r.returncode}: {(r.stderr or r.stdout)[-400:]}")
    return [ln for ln in (r.stdout or "").splitlines() if ln.strip()]


def _fetch_file(repo: Path, asset: dict[str, Any], base: Path, *, cache: Path | None = None) -> list[str]:
    """单文件资产（如 ONNX 模型）：直接下载到 files[].path，并按 sha256 校验。"""
    msgs: list[str] = []
    for f in asset.get("files", []):
        dest = base / f["path"]
        if dest.is_file() and (not f.get("sha256") or sha256_file(dest) == f["sha256"]):
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".part")
        msgs.append(f"{asset['name']}: 下载 {asset['url']} → {dest.relative_to(repo)}")
        _download(asset["url"], tmp)
        got = sha256_file(tmp)
        want = (f.get("sha256") or "").strip()
        if want and got != want:
            tmp.unlink(missing_ok=True)
            raise RuntimeError(f"{asset['name']}: sha256 mismatch（期望 {want}，实际 {got}）")
        tmp.replace(dest)
    return msgs


def fetch(repo: str | Path, platform: str, *, lock: dict[str, Any] | None = None,
          cache: Path | None = None) -> list[str]:
    """下载/构建缺失资产并返回消息列表；已完成校验的资产跳过。"""
    lk = lock or load_lock()
    repo_p = Path(repo)
    base = bin_dir(repo_p, platform)
    base.mkdir(parents=True, exist_ok=True)
    if not verify(repo_p, platform, lock=lk):
        return [f"{platform}: 全部资产已就绪（third_party/bin/{platform}）"]
    msgs: list[str] = []
    for a in _assets_for(lk, platform):
        kind = a.get("kind", "archive")
        if kind == "build":
            msgs += _fetch_build(repo_p, a, base, cache=cache)
        elif kind == "file":
            msgs += _fetch_file(repo_p, a, base, cache=cache)
        else:
            msgs += _fetch_archive(repo_p, a, base, cache=cache)
    problems = verify(repo_p, platform, lock=lk)
    if problems:
        raise RuntimeError("fetch 后校验仍失败: " + "; ".join(problems))
    return msgs


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="内置二进制资产下载/校验（adb / ffmpeg / node）")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--verify", action="store_true", help="只校验（默认）")
    g.add_argument("--fetch", action="store_true", help="下载/构建缺失资产")
    ap.add_argument("--repo", default=str(REPO_DEFAULT))
    ap.add_argument("--platform", default=None, help="平台键（默认按当前机器推断，如 darwin-arm64）")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    def _default_platform() -> str:
        import platform as _p

        mach = (_p.machine() or "").lower()
        arch = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "x86_64", "amd64": "x86_64"}.get(mach, mach)
        sysname = {"darwin": "darwin", "win32": "windows", "linux": "linux"}.get(sys.platform, sys.platform)
        return f"{sysname}-{arch}"

    plat = a.platform or _default_platform()
    repo = Path(a.repo).expanduser().resolve()
    try:
        if a.fetch:
            msgs = fetch(repo, plat)
            problems = verify(repo, plat)
        else:
            msgs = []
            problems = verify(repo, plat)
    except Exception as exc:  # noqa: BLE001
        if a.json:
            print(json.dumps({"ok": False, "platform": plat, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False))
        else:
            print(f"✘ {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    ok = not problems
    if a.json:
        print(json.dumps({"ok": ok, "platform": plat, "problems": problems, "messages": msgs}, ensure_ascii=False))
    else:
        for m in msgs:
            print(f"  {m}")
        for p in problems:
            print(f"✘ {p}", file=sys.stderr)
        if ok:
            print(f"✔ bins ok ({plat})")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
