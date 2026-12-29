#!/usr/bin/env python3
"""OCR 基准：延迟（cold / p50 / p95）与准确率（行召回 / CER），用于 M20 SLO 验收。

引擎：
  vision_accurate / vision_fast  macOS Vision（phonectl.perceive.ocr）
  rapidocr                       RapidOCR PP-OCRv6（services.vision.ocr_onnx.app.RapidOCRBackend）

两种数据集：
  合成（默认）    内置 3 张 1080x2340 白底黑字 UI
  真实截图        --images DIR（DIR/ground_truth.json 给出每张图的主要文字行；图片 .png/.jpg）

用法：
  .venv/bin/python tools/ocr-bench/bench.py --out /tmp/ocr-bench --repeat 3
  .venv/bin/python tools/ocr-bench/bench.py --engines vision_accurate,rapidocr --require-slo
  .venv/bin/python tools/ocr-bench/bench.py --images ~/Library/Application\\ Support/phone-ctl/ocr-real-bench \\
      --engines vision_accurate --rapid-max-sides 1400,0 --out /tmp/ocr-bench-real
"""
from __future__ import annotations

import argparse
import io
import json
import sys
import time
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image, ImageDraw, ImageFont  # noqa: E402

FONT_CANDIDATES = [
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/Library/Fonts/Arial Unicode.ttf",
]

SCENES = [
    ("logistics", ["取餐码 8 号", "提交订单", "欢迎使用 幸运咖", "预计 10 分钟"]),
    ("settings", ["设置", "蓝牙", "关于手机", "About Phone", "Bluetooth"]),
    ("mixed", ["订单已支付", "Pickup 8", "Latte 18.00", "门店 上海世纪大道店", "2026-12-22 18:30"]),
]


def _font(size: int) -> ImageFont.FreeTypeFont:
    for p in FONT_CANDIDATES:
        if Path(p).exists():
            try:
                return ImageFont.truetype(p, size)
            except Exception:  # noqa: BLE001
                continue
    return ImageFont.load_default()


def normalize(s: str) -> str:
    """比对用归一化：NFKC（全角→半角）+ 小写 + 只保留字母/数字/汉字（去空白与标点）。

    真实截图里 Vision/RapidOCR 常把半角括号/逗号识别成全角或把连字符识别成圆点，
    这类宽度/标点差异不算识别错误；文本内容（含 O/0 混淆、缺字）仍会被 CER 抓住。
    """
    import unicodedata

    s = unicodedata.normalize("NFKC", str(s or "")).lower()
    return "".join(ch for ch in s if ch.isalnum())


def cer(gt: str, pred: str) -> float:
    """字符错误率（编辑距离 / 参考长度；空参考时 pred 为空为 0 否则 1）。"""
    a, b = normalize(gt), normalize(pred)
    if not a:
        return 0.0 if not b else 1.0
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        for j, cb in enumerate(b, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (0 if ca == cb else 1))
        prev = cur
    return round(prev[len(b)] / len(a), 4)


def line_recall(lines: list[str], pred_text: str) -> tuple[int, int, float]:
    pred = normalize(pred_text)
    hit = sum(1 for line in lines if normalize(line) and normalize(line) in pred)
    total = len(lines)
    return hit, total, round(hit / total, 4) if total else 0.0


def make_image(lines: list[str], width: int = 1080, height: int = 2340) -> bytes:
    img = Image.new("RGB", (width, height), "white")
    d = ImageDraw.Draw(img)
    f_big, f_small = _font(46), _font(32)
    y = 260
    for i, line in enumerate(lines):
        font = f_small if (line.isascii() or len(line) > 16) else f_big
        d.text((80, y), line, font=font, fill=(15, 15, 15))
        # 模拟一条分隔线/按钮底纹，更接近真实界面
        d.rectangle([70, y + 78, width - 70, y + 80], fill=(220, 220, 220))
        y += 200
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def generate_dataset(out_dir: Path | None = None) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for name, lines in SCENES:
        png = make_image(lines)
        if out_dir is not None:
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / f"{name}.png").write_bytes(png)
        items.append({"name": name, "lines": lines, "png": png})
    return items


def load_real_dataset(images_dir: Path) -> list[dict[str, Any]]:
    """读取真实截图基准集：`<images_dir>/ground_truth.json` + 同目录图片。

    ground_truth.json 支持两种格式：
      {"settings.png": ["设置", "关于手机", ...], ...}
      [{"file": "settings.png", "lines": ["设置", ...]}, ...]
    未在清单中的图片忽略；清单中缺图的条目报错（避免静默少测）。
    """
    gt_path = images_dir / "ground_truth.json"
    if not gt_path.is_file():
        raise FileNotFoundError(f"缺少 ground_truth.json: {gt_path}")
    raw = json.loads(gt_path.read_text(encoding="utf-8"))
    entries: list[tuple[str, list[str]]] = []
    if isinstance(raw, dict):
        for fname, lines in raw.items():
            entries.append((str(fname), [str(x) for x in lines]))
    elif isinstance(raw, list):
        for item in raw:
            entries.append((str(item["file"]), [str(x) for x in item["lines"]]))
    else:
        raise ValueError("ground_truth.json 必须是 {文件名: [行...]} 或 [{file, lines}]")
    items: list[dict[str, Any]] = []
    for fname, lines in entries:
        p = images_dir / fname
        if not p.is_file():
            raise FileNotFoundError(f"ground_truth 引用的图片不存在: {p}")
        items.append({"name": fname, "lines": lines, "png": p.read_bytes()})
    if not items:
        raise ValueError(f"空的真实截图基准集: {images_dir}")
    return items


def substring_cer(gt: str, pred: str) -> float:
    """GT 文本片段在预测文本中出现的字符错误率（半全局编辑距离：允许 pred 前后有多余文字）。"""
    a, b = normalize(gt), normalize(pred)
    if not a:
        return 0.0
    if a in b:
        return 0.0
    if not b:
        return 1.0
    prev = [0] * (len(b) + 1)  # 自由跳过 pred 前缀
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        for j, cb in enumerate(b, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (0 if ca == cb else 1))
        prev = cur
    dist = min(prev)  # 自由跳过 pred 后缀
    return round(dist / len(a), 4)


def best_line_cer(gt_lines: list[str], pred_lines: list[str]) -> float:
    """真实截图用：每条 GT 行取与预测文本行中 CER 最小者，再取均值（额外识别出的文字不罚分）。"""
    if not gt_lines:
        return 0.0
    total = 0.0
    for line in gt_lines:
        best = min((substring_cer(line, pred) for pred in pred_lines), default=1.0)
        total += best
    return round(total / len(gt_lines), 4)


def _vision(level: str) -> Callable[[bytes], list[str]]:
    from phonectl.perceive.ocr import recognize

    def fn(png: bytes) -> list[str]:
        return [str(r.get("text", "")) for r in recognize(png, level=level)]

    return fn


def _rapid(max_side: int | None = None) -> Callable[[bytes], list[str]]:
    from services.vision.ocr_onnx.app import RapidOCRBackend

    if max_side is None:
        backend = RapidOCRBackend()
    else:
        import os

        old = os.environ.get("PHONECTL_OCR_MAX_SIDE")
        os.environ["PHONECTL_OCR_MAX_SIDE"] = str(max_side)
        try:
            backend = RapidOCRBackend()
        finally:
            if old is None:
                os.environ.pop("PHONECTL_OCR_MAX_SIDE", None)
            else:
                os.environ["PHONECTL_OCR_MAX_SIDE"] = old

    def fn(png: bytes) -> list[str]:
        return [str(b.get("text", "")) for b in backend.recognize(png)]

    return fn


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = max(0, min(len(s) - 1, int(round((len(s) - 1) * p))))
    return round(float(s[idx]), 2)


def run_engine(name: str, fn: Callable[[bytes], list[str]], dataset: list[dict[str, Any]],
               repeat: int = 3, *, real: bool = False) -> dict[str, Any]:
    # 冷启动：第一次调用（含模型/资源加载）
    t0 = time.perf_counter()
    try:
        first = fn(dataset[0]["png"])
        cold_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    except Exception as exc:  # noqa: BLE001
        return {"engine": name, "available": False, "error": f"{type(exc).__name__}: {exc}"}
    # 预热
    for _ in range(2):
        try:
            fn(dataset[0]["png"])
        except Exception:  # noqa: BLE001
            pass
    lat: list[float] = []
    preds: list[str] = []
    hit = total = 0
    best_cer_sum = 0.0
    best_cer_n = 0
    for item in dataset:
        t = time.perf_counter()
        texts = fn(item["png"])
        ms = (time.perf_counter() - t) * 1000.0
        lat.append(ms)
        pred = " ".join(texts)
        preds.append(pred)
        h, tot, _ = line_recall(item["lines"], pred)
        hit += h
        total += tot
        if real:
            best_cer_sum += best_line_cer(item["lines"], texts) * len(item["lines"])
            best_cer_n += len(item["lines"])
    for _ in range(max(0, repeat - len(dataset))):
        t = time.perf_counter()
        fn(dataset[len(lat) % len(dataset)]["png"])
        lat.append((time.perf_counter() - t) * 1000.0)
    gt_all = " ".join(" ".join(item["lines"]) for item in dataset)
    pred_all = " ".join(preds)
    return {
        "engine": name, "available": True,
        "cold_ms": cold_ms,
        "p50_ms": percentile(lat, 0.5), "p95_ms": percentile(lat, 0.95),
        "max_ms": round(max(lat), 2),
        "samples": len(lat),
        "line_hit": hit, "line_total": total, "line_recall": round(hit / total, 4) if total else 0.0,
        "chinese_recall": round(line_recall([l for it in dataset for l in it["lines"] if not l.isascii()], pred_all)[2], 4),
        "english_recall": round(line_recall([l for it in dataset for l in it["lines"] if l.isascii()], pred_all)[2], 4),
        # 真实截图：逐 GT 行取最佳匹配 CER 的均值（额外文字不罚分）；合成集：整篇 CER
        "cer": round(best_cer_sum / best_cer_n, 4) if (real and best_cer_n) else cer(gt_all, pred_all),
        "cer_mode": "best_line" if real else "concat",
        "texts": preds[0].split() if preds else [],
    }


def render_md(report: dict[str, Any]) -> str:
    ds_info = report["dataset"]
    source = ds_info.get("source", "synthetic")
    if source == "real":
        ds_desc = (f"- 数据集：真实截图 {ds_info['images']} 张（{ds_info.get('sizes', 'mixed')}），"
                   f"共 {ds_info['lines']} 行主要 UI 文本（不含状态栏时钟/小字）")
        cer_note = "归一化=NFKC+去空白标点；CER 取每条 GT 行在最佳预测行内的子串编辑距离均值（额外文字不罚分）"
        extra_note = "真实机型截图（Android Samsung + iPhone 设置/应用页）"
    else:
        ds_desc = (f"- 数据集：{ds_info['images']} 张 {ds_info['width']}x{ds_info['height']}，"
                   f"共 {ds_info['lines']} 行（中英混合）")
        cer_note = "CER 为整篇拼接文本的字符错误率"
        extra_note = "合成 UI 截图（1080x2340，字号 32/46）"
    lines = ["# OCR 基准报告", "",
             f"- 生成：{report['generated_at']}",
             ds_desc,
             f"- SLO：热态 P95 < {report['slo_ms']}ms、行召回 ≥ {report['slo_recall']:.0%}、CER ≤ {report['slo_cer']:.0%}",
             ""]
    lines += ["| 引擎 | 可用 | 冷启动 ms | P50 ms | P95 ms | 行召回 | 中文召回 | 英文召回 | CER | SLO |",
              "|---|---|---|---|---|---|---|---|---|---|"]
    for r in report["engines"]:
        if not r.get("available"):
            lines.append(f"| {r['engine']} | ❌ | - | - | - | - | - | - | - | {r.get('error', '')[:60]} |")
            continue
        ok = "✅" if r.get("slo_ok") else "❌"
        lines.append(f"| {r['engine']} | ✅ | {r['cold_ms']} | {r['p50_ms']} | {r['p95_ms']} | "
                     f"{r['line_hit']}/{r['line_total']} ({r['line_recall']:.0%}) | {r['chinese_recall']:.0%} | "
                     f"{r['english_recall']:.0%} | {r['cer']:.2%} | {ok} |")
    lines += ["", f"任何引擎达标：**{'YES' if report['any_slo_ok'] else 'NO'}**", "",
              f"> 说明：{extra_note}；{cer_note}；Vision 为首个调用后冷启动，RapidOCR 为 ONNX Runtime CPU。"]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="OCR 延迟/准确率基准")
    ap.add_argument("--engines", default="vision_accurate,vision_fast,rapidocr")
    ap.add_argument("--repeat", type=int, default=3, help="每引擎总计时样本数（至少与图片数相同）")
    ap.add_argument("--out", default=None, help="输出目录（report.json/report.md/images）")
    ap.add_argument("--images", default=None,
                    help="真实截图目录（含 ground_truth.json）；不传则用内置合成数据集")
    ap.add_argument("--rapid-max-sides", default=None,
                    help="逗号分隔的 RapidOCR 降采样边长（如 1400,0），生成 rapidocr@1400/rapidocr@0 对比引擎")
    ap.add_argument("--slo-ms", type=float, default=300.0)
    ap.add_argument("--slo-recall", type=float, default=0.90)
    ap.add_argument("--slo-cer", type=float, default=0.05)
    ap.add_argument("--require-slo", action="store_true", help="无任何引擎达标时退出码 1")
    args = ap.parse_args(argv)
    import datetime as dt

    out = Path(args.out) if args.out else None
    real = args.images is not None
    if real:
        ds = load_real_dataset(Path(args.images).expanduser())
        sizes: list[str] = []
        for item in ds:
            with Image.open(io.BytesIO(item["png"])) as im:
                s = f"{im.size[0]}x{im.size[1]}"
            if s not in sizes:
                sizes.append(s)
    else:
        ds = generate_dataset(out / "images" if out else None)
        sizes = ["1080x2340"]
    engines = [e.strip() for e in args.engines.split(",") if e.strip()]
    rapid_sides: list[int] = []
    if args.rapid_max_sides:
        rapid_sides = [int(x) for x in args.rapid_max_sides.split(",") if x.strip()]
    results: list[dict[str, Any]] = []
    for e in engines:
        if e == "vision_accurate":
            try:
                fn = _vision("accurate")
            except Exception as exc:  # noqa: BLE001
                results.append({"engine": e, "available": False, "error": str(exc)})
                continue
            r = run_engine(e, fn, ds, repeat=args.repeat, real=real)
        elif e == "vision_fast":
            fn = _vision("fast")
            r = run_engine(e, fn, ds, repeat=args.repeat, real=real)
        elif e == "rapidocr":
            if rapid_sides:
                for side in rapid_sides:
                    name = f"rapidocr@{side}"
                    fn = _rapid(side)
                    rr = run_engine(name, fn, ds, repeat=args.repeat, real=real)
                    if rr.get("available"):
                        rr["slo_ok"] = bool(rr["p95_ms"] < args.slo_ms and rr["line_recall"] >= args.slo_recall
                                            and rr["cer"] <= args.slo_cer)
                    results.append(rr)
                continue
            fn = _rapid()
            r = run_engine(e, fn, ds, repeat=args.repeat, real=real)
        else:
            r = {"engine": e, "available": False, "error": f"未知引擎 {e}"}
        if r.get("available"):
            r["slo_ok"] = bool(r["p95_ms"] < args.slo_ms and r["line_recall"] >= args.slo_recall
                               and r["cer"] <= args.slo_cer)
        results.append(r)
    report = {
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "dataset": {"source": "real" if real else "synthetic",
                    "images": len(ds), "width": 0 if real else 1080, "height": 0 if real else 2340,
                    "sizes": ", ".join(sizes),
                    "lines": sum(len(x["lines"]) for x in ds)},
        "images_dir": args.images,
        "slo_ms": args.slo_ms, "slo_recall": args.slo_recall, "slo_cer": args.slo_cer,
        "engines": results,
        "any_slo_ok": any(r.get("slo_ok") for r in results),
    }
    md = render_md(report)
    print(md)
    if out is not None:
        out.mkdir(parents=True, exist_ok=True)
        (out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        (out / "report.md").write_text(md, encoding="utf-8")
    if args.require_slo and not report["any_slo_ok"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
