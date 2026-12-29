#!/usr/bin/env python3
"""M23 稳定性压测（soak）：N 台虚拟设备并发反复执行流程，统计失败率/延迟/RSS/线程并出报告。

用法（仓库根目录，使用项目 .venv）：
  .venv/bin/python tools/soak.py --devices 20 --workers 8 --iterations 40 --out /tmp/soak20
  .venv/bin/python tools/soak.py --devices 4 --workers 4 --duration 10 --out /tmp/soak10s

退出码：0 = 达到阈值（fail_rate <= max_fail_rate、RSS 增长 <= max_rss_growth_mb、线程增长 <= max_threads_extra），1 = 未达标。

说明：内置虚拟驱动 SoakDriver（无真机依赖，验证控制面/流程引擎/设备池/证据写入在并发长跑下的稳定性与泄漏趋势）；
真机压测请结合 `phonectl run`/`phonectl fanout` 在外部循环并对真实设备执行。
"""
from __future__ import annotations

import argparse
import io
import json
import os
import shutil
import statistics
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image  # noqa: E402

from phonectl.config import Config  # noqa: E402
from phonectl.devices.pool import DevicePool  # noqa: E402
from phonectl.flows.engine import FlowEngine  # noqa: E402
from phonectl.models import Device, Observation  # noqa: E402
from phonectl.perceive.chain import PerceiveChain  # noqa: E402
from phonectl.perceive.tree import TreePerceiver  # noqa: E402
from phonectl.service import AppState  # noqa: E402

DEFAULT_FLOW = {
    "soak": {
        "description": "soak simulated flow",
        "steps": ["launch com.demo.app", "tap Menu", "wait Pickup 8", "type Latte", "swipe up", "observe"],
    }
}


def _rss_mb() -> float:
    try:
        import resource

        r = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        # macOS 返回字节，Linux 返回 KB
        return float(r) / (1024 * 1024) if sys.platform == "darwin" else float(r) / 1024
    except Exception:  # noqa: BLE001
        return 0.0


class SoakDriver:
    """虚拟多设备驱动：支持 DevicePool/FlowEngine 需要的全部接口，用于无真机稳定性压测。"""

    platform = "android"

    def __init__(self, devices: int = 1, *, step_ms: float = 0.0):
        self.devices = max(1, int(devices))
        self.step_ms = max(0.0, float(step_ms))
        self._controls: dict[str, int] = {}
        self._lock = threading.Lock()
        self._png_cache: bytes | None = None

    def _sleep(self) -> None:
        if self.step_ms > 0:
            time.sleep(self.step_ms / 1000.0)

    def _id(self, i: int) -> str:
        return f"soak-{i:03d}"

    def list_devices(self) -> list[Device]:
        return [Device(id=self._id(i), platform="android", name=f"SoakPhone {i}", state="ready",
                       meta={"width": 360, "height": 720}) for i in range(self.devices)]

    def _check(self, device_id: str) -> None:
        if not device_id.startswith("soak-"):
            raise RuntimeError(f"未知设备: {device_id}")

    def observe(self, device_id: str) -> Observation:
        self._check(device_id)
        return Observation(
            device_id=device_id,
            screen_text="Pickup 8 Add To Cart Menu",
            nodes=[
                {"type": "Button", "label": "Menu", "rect": [0, 660, 80, 60]},
                {"type": "Button", "label": "Add To Cart", "rect": [80, 560, 240, 60]},
                {"type": "StaticText", "value": "Pickup 8", "rect": [20, 80, 200, 30]},
                {"type": "TextField", "label": "Name", "rect": [20, 200, 300, 40]},
            ],
            shot_path=None, width=360, height=720,
        )

    def screenshot(self, device_id: str) -> bytes:
        self._check(device_id)
        self._sleep()
        if self._png_cache is None:
            buf = io.BytesIO()
            Image.new("RGB", (36, 72), (40, 120, 200)).save(buf, format="PNG")
            self._png_cache = buf.getvalue()
        return self._png_cache

    def tap(self, device_id: str, x: float, y: float, *, norm: bool = True) -> None:
        self._check(device_id)
        self._sleep()
        with self._lock:
            self._controls[device_id] = self._controls.get(device_id, 0) + 1

    def swipe(self, device_id: str, x1: float, y1: float, x2: float, y2: float,
              duration_ms: int = 300, *, norm: bool = True) -> None:
        self._check(device_id)
        self._sleep()

    def type_text(self, device_id: str, text: str) -> None:
        self._check(device_id)
        self._sleep()

    def press(self, device_id: str, key: str) -> None:
        self._check(device_id)

    def launch(self, device_id: str, bundle: str) -> None:
        self._check(device_id)
        self._sleep()

    def screen_size(self, device_id: str) -> tuple[int, int]:
        self._check(device_id)
        return 360, 720

    @property
    def controls(self) -> dict[str, int]:
        return dict(self._controls)


def _pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, max(0, int(round((len(s) - 1) * p))))
    return round(float(s[idx]), 2)


def _md(report: dict[str, Any]) -> str:
    c = report["config"]
    crit = report["criteria"]
    viol = report["violations"]
    lines = [
        "# phone-ctl Soak 压测报告", "",
        f"- 时间：{report['started_at']} → {report['finished_at']}",
        f"- 配置：devices={c['devices']} workers={c['workers']} "
        f"iterations={c['iterations']} duration={c['duration']}s",
        f"- 结果：{'✅ 通过' if report['ok'] else '❌ 未达标'}；总执行 {report['total']}，"
        f"成功 {report['ok_count']}，失败 {report['failed']}，失败率 {report['fail_rate']:.2%}",
        f"- 延迟(ms)：p50={report['p50_ms']} p95={report['p95_ms']} max={report['max_ms']}；"
        f"吞吐 {report['throughput_per_s']}/s",
        f"- 内存 RSS：初始 {report['rss_initial_mb']}MB → 最终 {report['rss_final_mb']}MB"
        f"（峰值 {report['rss_peak_mb']}MB，增长 {report['rss_growth_mb']}MB）",
        f"- 线程：初始 {report['threads_initial']} → 最终 {report['threads_final']}"
        f"（峰值 {report['threads_peak']}，增量 {report['threads_growth']}）",
        f"- 阈值：fail_rate≤{crit['max_fail_rate']:.2%}、RSS 增长≤{crit['max_rss_growth_mb']}MB、"
        f"线程增量≤{crit['max_threads_extra']}",
    ]
    if viol:
        lines += ["", "## 未达标项", *[f"- {v}" for v in viol]]
    if report["failures"]:
        lines += ["", f"## 失败样例（前 {len(report['failures'])} 条）"]
        for f in report["failures"]:
            lines.append(f"- {f['device']} {f['iteration']}: {f['error']}")
    lines += ["", "> 说明：内置虚拟驱动 SoakDriver；用于验证并发长跑下的稳定性/泄漏趋势，不代表真机性能。"]
    return "\n".join(lines) + "\n"


def run_soak(*, devices: int = 4, workers: int = 4, iterations: int = 8, duration: float = 0.0,
             flow: dict[str, Any] | None = None, out: str | Path | None = None,
             max_fail_rate: float = 0.0, max_rss_growth_mb: float = 64.0,
             max_threads_extra: int = 8, step_ms: float = 0.0,
             run_timeout: float = 30.0) -> dict[str, Any]:
    devices = int(devices)
    workers = int(workers)
    iterations = int(iterations)
    duration = float(duration)
    if devices < 1 or devices > 200:
        raise ValueError("devices 必须在 1..200")
    if workers < 1 or workers > 100:
        raise ValueError("workers 必须在 1..100")
    if iterations <= 0 and duration <= 0:
        raise ValueError("iterations 与 duration 至少一个 > 0")
    workers = min(workers, max(1, devices * 4))

    now_iso = lambda: datetime.now(timezone.utc).isoformat(timespec="seconds")
    started_at = now_iso()
    base = Path(out) if out is not None else Path(os.environ.get("TMPDIR") or "/tmp") / f"soak-{int(time.time())}"
    work = base / "work"
    if work.exists():
        shutil.rmtree(work, ignore_errors=True)
    (work / "profiles").mkdir(parents=True, exist_ok=True)
    (work / "templates").mkdir(parents=True, exist_ok=True)
    flow_def = flow or DEFAULT_FLOW
    flows_path = work / "profiles" / "soak-flows.json"
    flows_path.write_text(json.dumps(flow_def, ensure_ascii=False, indent=2), encoding="utf-8")
    cfg = Config(data_root=work, templates_dir=work / "templates", profiles_dir=work / "profiles", token="soak")
    cfg.ensure_dirs()
    driver = SoakDriver(devices, step_ms=step_ms)
    state = AppState(cfg, pool=DevicePool([driver]), chain=PerceiveChain([TreePerceiver()]))
    state.refresh_devices()
    # 预加载并校验流程（失败前置报错而非压测中途）
    from phonectl.flows.schema import parse_flow

    raw_flow = json.loads(flows_path.read_text(encoding="utf-8"))
    flow_name = next(k for k in raw_flow if not k.startswith("_"))
    parsed = parse_flow({"name": flow_name, **raw_flow[flow_name]})
    chain = PerceiveChain([TreePerceiver()])

    # 预生成一次 run 目录（流程引擎会写证据）；压测期间每轮清理以控制磁盘
    threads_initial = threading.active_count()
    rss_initial = _rss_mb()
    rss_peak = rss_initial
    threads_peak = threads_initial
    deadline = time.monotonic() + duration if duration > 0 else None
    counter_lock = threading.Lock()
    counters = {"next": 0, "done": 0, "ok": 0, "failed": 0}
    latencies: list[float] = []
    failures: list[dict[str, Any]] = []
    lat_lock = threading.Lock()

    def next_task() -> int | None:
        with counter_lock:
            if iterations > 0 and counters["next"] >= iterations:
                return None
            if deadline is not None and time.monotonic() >= deadline:
                return None
            if iterations <= 0 and deadline is None:
                return None
            idx = counters["next"]
            counters["next"] += 1
            return idx

    def one_iteration(idx: int) -> None:
        nonlocal rss_peak, threads_peak
        did = f"soak-{idx % devices:03d}"
        t0 = time.monotonic()
        ok = False
        err = None
        run_dir = None
        try:
            engine = FlowEngine(driver, chain, cfg)
            lease = state.pool.acquire_sync(did)
            try:
                res = engine.run(did, parsed, {}, run_id=f"soak-{idx:06d}-{did}")
                run_dir = cfg.runs_dir / res.run_id
                ok = bool(res.ok)
                if not ok:
                    err = res.error or "flow_failed"
            finally:
                state.pool.release_sync(lease)
        except Exception as exc:  # noqa: BLE001
            err = f"{type(exc).__name__}: {exc}"
        finally:
            if run_dir is not None and run_dir.exists():
                shutil.rmtree(run_dir, ignore_errors=True)
        dt_ms = (time.monotonic() - t0) * 1000.0
        with lat_lock:
            latencies.append(dt_ms)
            if not ok and len(failures) < 50:
                failures.append({"device": did, "iteration": idx, "error": err or "unknown"})
        with counter_lock:
            counters["done"] += 1
            counters["ok" if ok else "failed"] += 1
        rss_peak = max(rss_peak, _rss_mb())
        threads_peak = max(threads_peak, threading.active_count())

    def worker() -> None:
        while True:
            idx = next_task()
            if idx is None:
                return
            one_iteration(idx)

    t_start = time.monotonic()
    threads = [threading.Thread(target=worker, daemon=True, name=f"soak-{i}") for i in range(workers)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=None)
    elapsed = max(1e-6, time.monotonic() - t_start)
    rss_final = max(rss_peak, _rss_mb())
    threads_final = threading.active_count()
    threads_peak = max(threads_peak, threads_final)

    total = counters["done"]
    failed = counters["failed"]
    ok_count = counters["ok"]
    fail_rate = (failed / total) if total else 1.0
    rss_growth = max(0.0, round(rss_final - rss_initial, 2))
    threads_growth = max(0, threads_final - threads_initial)
    violations: list[str] = []
    if fail_rate > max_fail_rate:
        violations.append(f"fail_rate {fail_rate:.2%} > {max_fail_rate:.2%}")
    if rss_growth > max_rss_growth_mb:
        violations.append(f"rss_growth {rss_growth}MB > {max_rss_growth_mb}MB")
    if threads_growth > max_threads_extra:
        violations.append(f"threads_growth {threads_growth} > {max_threads_extra}")
    report = {
        "started_at": started_at, "finished_at": now_iso(),
        "config": {"devices": devices, "workers": workers, "iterations": iterations, "duration": duration},
        "total": total, "ok_count": ok_count, "failed": failed, "fail_rate": round(fail_rate, 6),
        "p50_ms": _pct(latencies, 0.5), "p95_ms": _pct(latencies, 0.95), "max_ms": round(max(latencies or [0.0]), 2),
        "elapsed_s": round(elapsed, 3), "throughput_per_s": round(total / elapsed, 2),
        "rss_initial_mb": round(rss_initial, 2), "rss_final_mb": round(rss_final, 2),
        "rss_peak_mb": round(rss_peak, 2), "rss_growth_mb": rss_growth,
        "threads_initial": threads_initial, "threads_final": threads_final,
        "threads_peak": threads_peak, "threads_growth": threads_growth,
        "criteria": {"max_fail_rate": max_fail_rate, "max_rss_growth_mb": max_rss_growth_mb,
                     "max_threads_extra": max_threads_extra},
        "violations": violations, "ok": not violations,
        "failures": failures,
    }
    if out is not None:
        base.mkdir(parents=True, exist_ok=True)
        (base / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        (base / "report.md").write_text(_md(report), encoding="utf-8")
    # 清理临时工作目录（run 目录等）
    shutil.rmtree(work, ignore_errors=True)
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="phone-ctl soak 稳定性压测（虚拟设备并发流程）")
    ap.add_argument("--devices", type=int, default=4, help="虚拟设备数 1..200")
    ap.add_argument("--workers", type=int, default=4, help="并发 worker 数")
    ap.add_argument("--iterations", type=int, default=8, help="总执行次数（0 表示按 duration）")
    ap.add_argument("--duration", type=float, default=0.0, help="运行秒数（0 表示按 iterations）")
    ap.add_argument("--out", default=None, help="报告输出目录（report.json/report.md）")
    ap.add_argument("--max-fail-rate", type=float, default=0.0)
    ap.add_argument("--max-rss-growth-mb", type=float, default=64.0)
    ap.add_argument("--max-threads-extra", type=int, default=8)
    ap.add_argument("--step-ms", type=float, default=0.0, help="虚拟驱动每步延迟毫秒（模拟真机慢速）")
    ap.add_argument("--flow-file", default=None, help="自定义流程 JSON（顶层 {流程名: {...}}）")
    args = ap.parse_args(argv)
    flow = None
    if args.flow_file:
        flow = json.loads(Path(args.flow_file).read_text(encoding="utf-8"))
    report = run_soak(devices=args.devices, workers=args.workers, iterations=args.iterations,
                      duration=args.duration, out=args.out, max_fail_rate=args.max_fail_rate,
                      max_rss_growth_mb=args.max_rss_growth_mb, max_threads_extra=args.max_threads_extra,
                      step_ms=args.step_ms, flow=flow)
    print(_md(report))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
