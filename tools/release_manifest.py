#!/usr/bin/env python3
"""生成 release manifest + SHA256SUMS（供 scripts/release.sh 调用，也可单独用）。

产物目录里的 `.dmg` → `darwin-<machine>`、`.apk` → `android`、`.msi` → `win32-amd64`，
其它归档用文件名 stem 作 key；manifest 结构与 `phonectl.upgrade.load_manifest` 对齐
（latest / min_version? / released_at / notes / downloads{key:{url,sha256,size}}）。

用法：
  python3 tools/release_manifest.py --out dist/releases/v0.1.0 --version 0.1.0 --notes "内测版"
  python3 tools/release_manifest.py --out dist/releases/v0.1.0 --version 0.1.0 \
      --url-base https://dl.example.com/phonectl/v0.1.0        # 只重写下载前缀，不重新构建产物
"""
from __future__ import annotations

import argparse
import hashlib
import json
import platform
import sys
import time
from pathlib import Path

ARCHIVE_SUFFIXES = (".dmg", ".apk", ".msi", ".zip", ".tar.gz")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def platform_key_for(path: Path) -> str:
    suffix = path.suffix.lower()
    name = path.name.lower()
    if suffix == ".dmg":
        return f"darwin-{(platform.machine() or '').lower()}"
    if suffix == ".apk":
        return "android"
    if suffix == ".msi":
        return "win32-amd64"
    if suffix == ".zip" and "-win-" in name:
        # electron-builder Windows 绿色 zip：PhoneCtl-<ver>-win-x64.zip / -win-arm64.zip
        if "arm64" in name:
            return "win32-arm64"
        return "win32-amd64"
    return path.stem


def build_manifest(out_dir: str | Path, version: str, *, notes: str = "",
                   url_base: str = "", min_version: str = "") -> dict:
    """扫描产物目录，写 release-manifest.json 与 SHA256SUMS，返回 manifest dict。"""
    out = Path(out_dir).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    base = url_base.rstrip("/")
    downloads: dict[str, dict] = {}
    for p in sorted(out.iterdir()):
        if not p.is_file() or p.name in ("SHA256SUMS", "release-manifest.json"):
            continue
        if not p.name.endswith(ARCHIVE_SUFFIXES):
            continue
        url = f"{base}/{p.name}" if base else p.as_uri()
        downloads[platform_key_for(p)] = {"url": url, "sha256": sha256_file(p), "size": p.stat().st_size}
    manifest: dict = {
        "latest": version,
        "released_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "notes": notes,
        "downloads": downloads,
    }
    if min_version:
        manifest["min_version"] = min_version
    (out / "release-manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    sums = [f"{sha256_file(p)}  {p.name}" for p in sorted(out.iterdir())
            if p.is_file() and p.name != "SHA256SUMS"]
    (out / "SHA256SUMS").write_text("\n".join(sums) + ("\n" if sums else ""), encoding="utf-8")
    return manifest


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="生成 release manifest + SHA256SUMS")
    ap.add_argument("--out", required=True, help="产物目录（已含 .dmg/.apk 等）")
    ap.add_argument("--version", required=True, help="发布版本号 X.Y.Z")
    ap.add_argument("--notes", default="", help="发布说明")
    ap.add_argument("--url-base", default="", help="下载地址前缀；缺省用 file:// 绝对路径")
    ap.add_argument("--min-version", default="", help="可选：低于此版本不兼容")
    ap.add_argument("--json", action="store_true", help="把 manifest 打到 stdout")
    a = ap.parse_args(argv)
    m = build_manifest(a.out, a.version, notes=a.notes, url_base=a.url_base, min_version=a.min_version)
    out = Path(a.out).expanduser().resolve()
    print(f"  ✔ {out / 'release-manifest.json'}")
    print(f"  ✔ {out / 'SHA256SUMS'}")
    for k, v in m["downloads"].items():
        print(f"    downloads[{k}]: {Path(v['url']).name} {v['size']} bytes")
    if a.json:
        print(json.dumps(m, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
