#!/usr/bin/env python3
"""真机/设备只读微基准：observe / screenshot 延迟（可选 --allow-actions 才测 tap/swipe/back）。

默认只读，不改设备状态：适合随时对已连接设备采集真实传输+渲染延迟。
用法：
  .venv/bin/python tools/bench-real.py --iterations 5 --out /tmp/bench-real --json
  .venv/bin/python tools/bench-real.py --device <UDID> --iterations 3
  .venv/bin/python tools/bench-real.py --allow-actions --iterations 3  # 仅限测试机/用户自行授权，动作安全自负

退出码：0 成功；1 无设备/参数或运行错误。
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _stats(samples: list[float]) -> dict[str, float]:
    if not samples:
        return {"count": 0, "mean": 0.0, "p50": 0.0, "p95": 0.0, "max": 0.0}
    xs = sorted(samples)

    def pct(p: float) -> float:
        idx = min(len(xs) - 1, max(0, int(round((len(xs) - 1) * p))))
        return round(xs[idx], 3)

    return {"count": len(xs), "mean": round(statistics.mean(xs), 3), "p50": pct(0.5),
            "p95": pct(0.95), "max": round(xs[-1], 3)}


def run_real_bench(state: Any, device_id: str, *, iterations: int = 5,
                   allow_actions: bool = False, out_dir: str | None = None,
                   backend: str = "injected") -> dict[str, Any]:
    iterations = max(1, int(iterations))
    lat: dict[str, list[float]] = {"observe_ms": [], "screenshot_ms": []}
    if allow_actions:
        lat.update({"tap_ms": [], "back_ms": []})
    errors: list[str] = []
    for _ in range(iterations):
        t0 = time.perf_counter()
        try:
            state.observe(device_id)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"observe: {type(exc).__name__}: {exc}")
        lat["observe_ms"].append((time.perf_counter() - t0) * 1000)
        t0 = time.perf_counter()
        try:
            state.screenshot(device_id)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"screenshot: {type(exc).__name__}: {exc}")
        lat["screenshot_ms"].append((time.perf_counter() - t0) * 1000)
        if allow_actions:
            t0 = time.perf_counter()
            try:
                state.tap_xy(device_id, 0.5, 0.5)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"tap: {type(exc).__name__}: {exc}")
            lat["tap_ms"].append((time.perf_counter() - t0) * 1000)
            t0 = time.perf_counter()
            try:
                drv = state.driver(device_id)
                drv.press(device_id, "back")
            except Exception as exc:  # noqa: BLE001
                errors.append(f"back: {type(exc).__name__}: {exc}")
            lat["back_ms"].append((time.perf_counter() - t0) * 1000)
    td = Path(out_dir) if out_dir else Path("/tmp")
    td.mkdir(parents=True, exist_ok=True)
    report: dict[str, Any] = {
        "ok": not errors, "kind": "device-microbench", "backend": backend,
        "device_id": device_id, "iterations": iterations, "allow_actions": bool(allow_actions),
        "latency_ms": {k: _stats(v) for k, v in lat.items()}, "errors": errors[:10],
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "notes": ["默认只读（observe/screenshot）；tap/back 仅 --allow-actions 时执行",
                  "结果受设备屏幕/网络/WDA/ADB/scrcpy 状态影响，仅代表当次实测"],
    }
    out = td / "bench-real.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    report["report_path"] = str(out)
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description="真机只读微基准（observe/screenshot）")
    ap.add_argument("--device", default=None, help="设备 id（默认第一台 ready 设备）")
    ap.add_argument("--iterations", type=int, default=5)
    ap.add_argument("--allow-actions", action="store_true", help="额外测 tap/back（慎用；会操作设备）")
    ap.add_argument("--out", default=None)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    try:
        from phonectl.cli import _make_state
        from phonectl.config import Config

        state = _make_state(Config())
        state.refresh_devices()
        devs = state.pool.list_devices()
        if not devs:
            print("（无已连接设备）", file=sys.stderr)
            return 1
        did = args.device
        if not did:
            ready = [d for d in devs if getattr(d, "state", "") == "ready"] or devs
            did = ready[0].id
        rep = run_real_bench(state, did, iterations=args.iterations,
                             allow_actions=bool(args.allow_actions), out_dir=args.out,
                             backend=str(getattr(state.pool.list_devices()[0], "platform", "")))
    except Exception as exc:  # noqa: BLE001
        print(f"bench-real 失败: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        print(f"真机微基准 device={rep['device_id']} backend={rep['backend']} iterations={rep['iterations']}")
        for k, s in rep["latency_ms"].items():
            print(f"  {k:14s} p50={s['p50']:.2f} p95={s['p95']:.2f} max={s['max']:.2f} ms")
        if rep["errors"]:
            print("错误:", rep["errors"][:3])
        print(f"报告: {rep['report_path']}")
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
