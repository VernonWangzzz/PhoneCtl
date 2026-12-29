"""下载 YOLOX-Tiny ONNX（Apache-2.0 模型，GitHub release）并校验 SHA-256。

用法：
  .venv/bin/python -m services.vision.download_models            # 下载到 ~/.cache/phonectl/yolox_tiny.onnx
  .venv/bin/python -m services.vision.download_models --force    # 重新下载
"""
from __future__ import annotations

import hashlib
import os
import sys
import urllib.request
from pathlib import Path

MODEL_URL = "https://github.com/Megvii-BaseDetection/YOLOX/releases/download/0.1.1rc0/yolox_tiny.onnx"
MODEL_SHA256 = "427cc366d34e27ff7a03e2899b5e3671425c262ea2291f88bb942bc1cc70b0f7"
DEFAULT_OUT = Path("~/.cache/phonectl/yolox_tiny.onnx").expanduser()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(out: Path = DEFAULT_OUT, *, force: bool = False) -> Path:
    out = Path(out).expanduser()
    if out.is_file() and not force:
        got = sha256_file(out)
        if got == MODEL_SHA256:
            print(f"✔ 已存在且校验通过: {out} ({out.stat().st_size} 字节, sha256={got})")
            return out
        print(f"⚠ 现有文件校验不匹配，重新下载: {out}")
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(out.suffix + ".part")
    print(f"⬇ {MODEL_URL} → {out}")
    with urllib.request.urlopen(MODEL_URL, timeout=120) as resp, tmp.open("wb") as f:
        while True:
            buf = resp.read(1 << 20)
            if not buf:
                break
            f.write(buf)
    got = sha256_file(tmp)
    if got != MODEL_SHA256:
        tmp.unlink(missing_ok=True)
        raise SystemExit(f"✘ SHA-256 校验失败: got={got} expected={MODEL_SHA256}")
    os.replace(tmp, out)
    print(f"✔ 下载完成: {out} ({out.stat().st_size} 字节, sha256={got})")
    return out


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args(argv)
    download(Path(args.out), force=args.force)
    return 0


if __name__ == "__main__":
    sys.exit(main())
