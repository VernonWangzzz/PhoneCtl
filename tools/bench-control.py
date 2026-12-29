#!/usr/bin/env python3
"""控制面统一微基准（无真机依赖的确定性基线）：observe/tap/screenshot/flow/群控 延迟。

用途：给控制面/流程引擎/设备池开销建立可回归基线（CPU/内存/逻辑变化趋势）；真机网络/编码/OCR 性能请分别参考
`tools/ocr-bench/bench.py`、`docs/android.md`、`docs/ios.md`、`tools/soak-real.py`。

用法：
  .venv/bin/python tools/bench-control.py --devices 4 --iterations 50 --out /tmp/bench-control
  .venv/bin/python tools/bench-control.py --devices 2 --iterations 5 --json

输出：JSON 延迟分位（p50/p95/max/mean，单位 ms）与群控吞吐；退出码 0 成功、1 参数/运行错误。
"""
from __future__ import annotations

import argparse
import io
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image  # noqa: E402

from phonectl.config import Config  # noqa: E402
from phonectl.devices.pool import DevicePool  # noqa: E402
from phonectl.models import Device, Observation  # noqa: E402
from phonectl.perceive.chain import PerceiveChain  # noqa: E402
from phonectl.perceive.tree import TreePerceiver  # noqa: E402
from phonectl.service import AppState  # noqa: E402

NODES = [
    {"type": "Button", "label": "Menu", "rect": [0, 780, 80, 60]},
    {"type": "Button", "label": "Add To Cart", "rect": [80, 700, 240, 60]},
    {"type": "StaticText", "value": "Pickup 8", "rect": [20, 80, 200, 30]},
]


class BenchDriver:
    platform: Any = "ios"

    def __init__(self, n: int, width: int = 402, height: int = 874):
        self.n = max(1, int(n))
        self.width = width
        self.height = height
        buf = io.BytesIO()
        Image.new("RGB", (width, height), (250, 255, 255)).save(buf, format="PNG")
        self._png = buf.getvalue()
        self.taps = 0

    def _devs(self) -> list[Device]:
        return [Device(id=f"bench-{i}", platform=self.platform, state="ready", name=f"Bench-{i}")
                for i in range(self.n)]

    def list_devices(self) -> list[Device]:
        return self._devs()

    def observe(self, device_id: str) -> Observation:
        text = " ".join(str(x.get("label") or x.get("value") or "") for x in NODES)
        return Observation(device_id=device_id, screen_text=text, nodes=list(NODES),
                           shot_path=None, width=self.width, height=self.height)

    def screenshot(self, device_id: str) -> bytes:
        return self._png

    def tap(self, device_id: str, x: float, y: float, *, norm: bool = True) -> None:
        self.taps += 1

    def swipe(self, device_id: str, x1: float, y1: float, x2: float, y2: float,
              duration_ms: int = 300, *, norm: bool = True) -> None:
        return None

    def type_text(self, device_id: str, text: str) -> None:
        return None

    def press(self, device_id: str, key: str) -> None:
        return None

    def launch(self, device_id: str, bundle: str) -> None:
        return None

    def screen_size(self, device_id: str) -> tuple[int, int]:
        return self.width, self.height


def _stats(samples: list[float]) -> dict[str, float]:
    if not samples:
        return {"count": 0, "mean": 0.0, "p50": 0.0, "p95": 0.0, "max": 0.0}
    xs = sorted(samples)

    def pct(p: float) -> float:
        idx = min(len(xs) - 1, max(0, int(round((len(xs) - 1) * p))))
        return round(xs[idx], 3)

    return {"count": len(xs), "mean": round(statistics.mean(xs), 3), "p50": pct(0.5),
            "p95": pct(0.95), "max": round(xs[-1], 3)}


def run_bench(devices: int = 4, iterations: int = 30, *, concurrency: int = 4,
              out_dir: str | None = None) -> dict[str, Any]:
    devices = max(1, int(devices))
    iterations = max(1, int(iterations))
    concurrency = max(1, int(concurrency))
    td = Path(out_dir) if out_dir else Path(tempfile.mkdtemp(prefix="phonectl-bench-"))
    td.mkdir(parents=True, exist_ok=True)
    cfg = Config(data_root=td, templates_dir=td, profiles_dir=td)
    cfg.ensure_dirs()
    drv = BenchDriver(devices)
    st = AppState(cfg, pool=DevicePool([drv]), chain=PerceiveChain([TreePerceiver()]))
    st.refresh_devices()
    devs = [f"bench-{i}" for i in range(devices)]
    flows_data = {"bench": {"description": "bench", "steps": ["observe", "tap Menu"]}}

    lat: dict[str, list[float]] = {"observe_ms": [], "screenshot_ms": [], "tap_ms": [],
                                   "flow_run_ms": [], "group_action_ms": []}
    for i in range(iterations):
        t0 = time.perf_counter()
        st.observe(devs[i % devices])
        lat["observe_ms"].append((time.perf_counter() - t0) * 1000)
        t0 = time.perf_counter()
        st.screenshot(devs[i % devices])
        lat["screenshot_ms"].append((time.perf_counter() - t0) * 1000)
        t0 = time.perf_counter()
        st.tap_xy(devs[i % devices], 0.5, 0.5)
        lat["tap_ms"].append((time.perf_counter() - t0) * 1000)
        t0 = time.perf_counter()
        res = st.run_sync("bench", devs[i % devices], flows_data=flows_data)
        lat["flow_run_ms"].append((time.perf_counter() - t0) * 1000)
        if not res.ok:
            raise RuntimeError(f"bench flow failed: {res.error}")
        t0 = time.perf_counter()
        st.broadcast_action(devs, "tap", {"x": 0.5, "y": 0.5}, jitter_ms=0, max_workers=concurrency)
        lat["group_action_ms"].append((time.perf_counter() - t0) * 1000)

    report: dict[str, Any] = {
        "ok": True, "kind": "control-microbench", "driver": "BenchDriver(in-process fake)",
        "devices": devices, "iterations": iterations, "group_max_workers": concurrency,
        "latency_ms": {k: _stats(v) for k, v in lat.items()},
        "notes": [
            "仅控制面/流程引擎/设备池/PNG 编码开销基线，不含真机 USB/WiFi 传输与设备渲染",
            "OCR 基准见 tools/ocr-bench/bench.py；真机流/交互延迟见 docs/android.md、docs/ios.md、tools/soak-real.py",
        ],
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    out = td / "bench-control.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    report["report_path"] = str(out)
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description="控制面统一微基准（无真机）")
    ap.add_argument("--devices", type=int, default=4)
    ap.add_argument("--iterations", type=int, default=30)
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--out", default=None)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    try:
        rep = run_bench(args.devices, args.iterations, concurrency=args.concurrency, out_dir=args.out)
    except Exception as exc:  # noqa: BLE001
        print(f"bench 失败: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        print(f"控制面微基准（devices={rep['devices']} iterations={rep['iterations']}）")
        for k, s in rep["latency_ms"].items():
            print(f"  {k:16s} p50={s['p50']:.3f} p95={s['p95']:.3f} max={s['max']:.3f} ms")
        print(f"报告: {rep['report_path']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
