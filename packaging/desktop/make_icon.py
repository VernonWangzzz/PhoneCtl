#!/usr/bin/env python3
"""生成应用图标：`AppIcon.icns`（macOS）+ `AppIcon.ico`（Windows 多尺寸）。

图案与 `web/js/icons.js` 的 `logo` 一致：蓝紫渐变圆角方块（#3b82f6 → #6366f1）+ 白色手机线框。

用法：
  python3 packaging/desktop/make_icon.py                       # 输出到 packaging/desktop/AppIcon.{icns,ico}
  python3 packaging/desktop/make_icon.py --out /tmp/AppIcon.icns
macOS 上会用 `iconutil` 打包 .icns；其它平台只产出 .ico 与 1024 png。
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

try:
    from PIL import Image, ImageDraw
except Exception as exc:  # noqa: BLE001
    print(f"✘ 需要 Pillow: {exc}", file=sys.stderr)
    sys.exit(2)

SIZE = 1024
GRAD_FROM = (59, 130, 246)   # #3b82f6
GRAD_TO = (99, 102, 241)     # #6366f1
ICNS_SIZES = [(16, "16x16"), (32, "16x16@2x"), (32, "32x32"), (64, "32x32@2x"),
              (128, "128x128"), (256, "128x128@2x"), (256, "256x256"), (512, "256x256@2x"),
              (512, "512x512"), (1024, "512x512@2x")]


def draw_icon(size: int = SIZE) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    # 渐变底（按 x+y 混合，得到 135° 方向）
    grad = Image.new("RGBA", (size, size))
    px = grad.load()
    for y in range(size):
        for x in range(size):
            t = (x + y) / float(2 * size - 2)
            px[x, y] = (int(GRAD_FROM[0] + (GRAD_TO[0] - GRAD_FROM[0]) * t),
                        int(GRAD_FROM[1] + (GRAD_TO[1] - GRAD_FROM[1]) * t),
                        int(GRAD_FROM[2] + (GRAD_TO[2] - GRAD_FROM[2]) * t), 255)
    # 圆角遮罩（留 6% 边距，符合 macOS 图标观感）
    pad = int(size * 0.06)
    mask = Image.new("L", (size, size), 0)
    md = ImageDraw.Draw(mask)
    md.rounded_rectangle([pad, pad, size - pad, size - pad], radius=int(size * 0.22), fill=255)
    img.paste(grad, (0, 0), mask)

    d = ImageDraw.Draw(img)
    # 手机线框：居中圆角矩形 + 顶部开孔 + Home 条
    w, h = int(size * 0.34), int(size * 0.52)
    x0, y0 = (size - w) // 2, (size - h) // 2
    stroke = max(4, int(size * 0.022))
    d.rounded_rectangle([x0, y0, x0 + w, y0 + h], radius=int(size * 0.055), outline=(255, 255, 255, 255), width=stroke)
    # 顶部听筒
    nw, nh = int(w * 0.26), max(3, int(size * 0.016))
    d.rounded_rectangle([(size - nw) // 2, y0 + int(h * 0.075), (size + nw) // 2, y0 + int(h * 0.075) + nh],
                        radius=nh, fill=(255, 255, 255, 235))
    # 底部横条
    bw, bh = int(w * 0.34), max(3, int(size * 0.016))
    d.rounded_rectangle([(size - bw) // 2, y0 + h - int(h * 0.11), (size + bw) // 2, y0 + h - int(h * 0.11) + bh],
                        radius=bh, fill=(255, 255, 255, 235))
    return img


def build_icns(out: Path, master: Image.Image) -> bool:
    iconutil = shutil.which("iconutil")
    if not iconutil:
        return False
    iconset = out.with_suffix(".iconset")
    if iconset.exists():
        shutil.rmtree(iconset)
    iconset.mkdir(parents=True)
    for px, name in ICNS_SIZES:
        master.resize((px, px), Image.Resampling.LANCZOS).save(iconset / f"icon_{name}.png")
    r = subprocess.run([iconutil, "-c", "icns", str(iconset), "-o", str(out)],
                       capture_output=True, text=True, timeout=120)
    shutil.rmtree(iconset, ignore_errors=True)
    if r.returncode != 0:
        raise RuntimeError(f"iconutil 失败: {r.stderr.strip()[:200]}")
    return True


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="生成 PhoneCtl 应用图标（.icns / .ico）")
    ap.add_argument("--out", default=str(Path(__file__).resolve().with_name("AppIcon.icns")))
    ap.add_argument("--size", type=int, default=SIZE)
    a = ap.parse_args(argv)
    out = Path(a.out).expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    master = draw_icon(a.size)
    ico = out.with_suffix(".ico")
    master.save(ico, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    png = out.with_suffix(".png")
    master.save(png)
    ok_icns = False
    if out.suffix == ".icns":
        if build_icns(out, master):
            ok_icns = True
        else:
            print("⚠ 非 macOS（没有 iconutil）：只生成了 .ico 与 .png", file=sys.stderr)
    else:
        out = png
    print(f"✔ 图标已生成: {out if ok_icns else png} | {ico}")
    return 0 if ok_icns or sys.platform != "darwin" else 1


if __name__ == "__main__":
    raise SystemExit(main())
