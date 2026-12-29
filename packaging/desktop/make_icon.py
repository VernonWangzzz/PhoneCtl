#!/usr/bin/env python3
"""生成应用图标：`AppIcon.icns`（macOS）+ `AppIcon.ico`（Windows 多尺寸）。

图案与 `assets/logo-mark.svg` / `web/favicon.svg` 一致：蓝紫渐变圆角方块（#2563EB → #7C3AED）+ 白色手机 + 自动点击准星。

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
GRAD_FROM = (37, 99, 235)    # #2563EB
GRAD_MID = (79, 70, 229)     # #4F46E5
GRAD_TO = (124, 58, 237)     # #7C3AED
ICNS_SIZES = [(16, "16x16"), (32, "16x16@2x"), (32, "32x32"), (64, "32x32@2x"),
              (128, "128x128"), (256, "128x128@2x"), (256, "256x256"), (512, "256x256@2x"),
              (512, "512x512"), (1024, "512x512@2x")]


def draw_icon(size: int = SIZE) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    # 渐变底（按 x+y 混合，135° 方向，三段色标与 logo-mark.svg 对齐）
    grad = Image.new("RGBA", (size, size))
    px = grad.load()
    for y in range(size):
        for x in range(size):
            t = (x + y) / float(2 * size - 2)
            if t < 0.55:
                u = t / 0.55
                c0, c1 = GRAD_FROM, GRAD_MID
            else:
                u = (t - 0.55) / 0.45
                c0, c1 = GRAD_MID, GRAD_TO
            px[x, y] = (int(c0[0] + (c1[0] - c0[0]) * u),
                        int(c0[1] + (c1[1] - c0[1]) * u),
                        int(c0[2] + (c1[2] - c0[2]) * u), 255)
    # 圆角遮罩（留 6% 边距，符合 macOS 图标观感）
    pad = int(size * 0.06)
    mask = Image.new("L", (size, size), 0)
    md = ImageDraw.Draw(mask)
    md.rounded_rectangle([pad, pad, size - pad, size - pad], radius=int(size * 0.22), fill=255)
    img.paste(grad, (0, 0), mask)

    # 把 logo-mark.svg 的 256 坐标系映射进内缩区域
    inner = size - 2 * pad

    def S(v: float) -> float:
        return pad + v / 256.0 * inner

    def R(v: float) -> int:
        return max(1, int(round(v / 256.0 * inner)))

    # 手机内部半透明底（ImageDraw 不混合 alpha，需 overlay + alpha_composite）
    ov0 = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    od0 = ImageDraw.Draw(ov0)
    od0.rounded_rectangle([S(72), S(28), S(184), S(228)], radius=R(28), fill=(255, 255, 255, 26))
    img = Image.alpha_composite(img, ov0)
    d = ImageDraw.Draw(img)
    # 手机轮廓
    stroke = R(10)
    d.rounded_rectangle([S(72), S(28), S(184), S(228)], radius=R(28),
                        outline=(255, 255, 255, 255), width=stroke)
    # 顶部听筒 / 底部指示条
    d.rounded_rectangle([S(111), S(41), S(145), S(49)], radius=R(4), fill=(255, 255, 255, 230))
    d.rounded_rectangle([S(106), S(198), S(150), S(206)], radius=R(4), fill=(255, 255, 255, 205))

    # 自动点击准星：半透明外圈 + 青色内圈 + 白点
    cx, cy = S(128), S(126)
    ov = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    od = ImageDraw.Draw(ov)
    r38 = R(38)
    od.ellipse([cx - r38, cy - r38, cx + r38, cy + r38], fill=(255, 255, 255, 34))
    img = Image.alpha_composite(img, ov)
    d = ImageDraw.Draw(img)
    r22 = R(22)
    d.ellipse([cx - r22, cy - r22, cx + r22, cy + r22], fill=(103, 232, 249, 255))
    r9 = R(9)
    d.ellipse([cx - r9, cy - r9, cx + r9, cy + r9], fill=(255, 255, 255, 255))
    # 四条准星刻度（圆头）
    tw = R(7)
    ticks = [((128, 74), (128, 87)), ((128, 165), (128, 178)),
             ((76, 126), (89, 126)), ((167, 126), (180, 126))]
    for a, b in ticks:
        x1, y1, x2, y2 = S(a[0]), S(a[1]), S(b[0]), S(b[1])
        d.line([x1, y1, x2, y2], fill=(255, 255, 255, 255), width=tw)
        for xx, yy in ((x1, y1), (x2, y2)):
            d.ellipse([xx - tw / 2, yy - tw / 2, xx + tw / 2, yy + tw / 2], fill=(255, 255, 255, 255))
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
