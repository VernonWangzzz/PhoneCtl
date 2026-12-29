#!/usr/bin/env python3
"""真机只读巡检压测（soak-real，M23 稳定性）。

对运行中的控制面（phonectl serve）按设备循环执行只读操作：
  GET /devices/{id}/screenshot   校验 PNG/JPEG + 时延
  GET /devices/{id}/observe      校验 JSON + 时延
  GET /devices/{id}/stream       采样 MJPEG 边界帧数（首帧与帧数）

可选 `--interactive`：额外起每设备一个低频交互线程，按 `--flow-map`（默认 android=soak-android,ios=soak-ios）
循环跑 `--flows`（默认 profiles/soak-interactive.json）里的安全流程——只在系统「设置」内 启动→点进子页→上下滑动→返回，
幂等、不改系统设置、不碰用户 App；用来同时压 tap/swipe 交互链路并把每次 run 的证据落盘。
不加 `--interactive` 时与旧版一致：只读，不发送 tap/swipe/type。

用法：
  .venv/bin/python tools/soak-real.py --token phonectl --out /tmp/soak-real
  .venv/bin/python tools/soak-real.py --devices R5CX00FAKE01,00008030-001A2B3C4D5E001E --iterations 5 --stream-seconds 2
  .venv/bin/python tools/soak-real.py --devices a1b2c3d4e5f60718,00008030-001A2B3C4D5E001E --duration 1800 --interactive --action-interval 25 --out /tmp/soak-real-interactive
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import threading
import time
from pathlib import Path
from typing import Any

import httpx

PNG_SIG = b"\x89PNG\r\n\x1a\n"
ROOT = Path(__file__).resolve().parents[1]
DEFAULT_FLOW_MAP = {"android": "soak-android", "ios": "soak-ios"}
DEFAULT_FLOWS_FILE = ROOT / "profiles" / "soak-interactive.json"


def pct(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    return round(float(s[max(0, min(len(s) - 1, int(round((len(s) - 1) * p))))]), 2)


def list_devices(base_url: str, token: str, timeout: float = 10.0) -> list[dict[str, Any]]:
    r = httpx.get(base_url.rstrip("/") + "/devices", headers={"X-PhoneCtl-Token": token}, timeout=timeout)
    r.raise_for_status()
    data = r.json()
    if isinstance(data, dict):
        data = data.get("devices", [])
    return [d for d in data if isinstance(d, dict)]


def sample_stream(client: httpx.Client, base_url: str, token: str, device_id: str,
                  seconds: float) -> tuple[int, int, float | None, str | None]:
    """读取 /stream 采样 seconds 秒；返回 (frames, bytes, first_frame_ms, error)。

    FramePump 只在画面变化时推送新帧（静态屏幕只会收到首帧），因此以“首帧是否到达”
    和首帧时延为判据，不把静态屏幕的帧数当 fps 失败。
    """
    frames = 0
    nbytes = 0
    first_ms: float | None = None
    err = None
    url = base_url.rstrip("/") + f"/devices/{device_id}/stream"
    t0 = time.monotonic()
    end = t0 + seconds
    try:
        with client.stream("GET", url, headers={"X-PhoneCtl-Token": token},
                           timeout=httpx.Timeout(6.0, read=min(1.0, max(0.2, seconds)))) as r:
            if r.status_code != 200:
                return 0, 0, None, f"http_{r.status_code}"
            buf = b""
            it = r.iter_bytes(chunk_size=4096)
            while time.monotonic() < end:
                try:
                    chunk = next(it)
                except StopIteration:
                    break
                except httpx.ReadTimeout:
                    continue
                nbytes += len(chunk)
                buf += chunk
                c = buf.count(b"--frame")
                if c:
                    frames += c
                    if first_ms is None:
                        first_ms = round((time.monotonic() - t0) * 1000.0, 2)
                buf = buf[-16:]
    except Exception as exc:  # noqa: BLE001
        err = f"{type(exc).__name__}: {exc}"
    if err is None and frames == 0:
        err = "no_first_frame"
    return frames, nbytes, first_ms, err


def run_real_soak(base_url: str = "http://127.0.0.1:8840", token: str = "phonectl",
                  devices: list[str] | None = None, iterations: int = 3, duration: float = 0.0,
                  stream_seconds: float = 2.0, timeout: float = 15.0,
                  out: str | Path | None = None, max_fail_rate: float = 0.0,
                  min_fps: float = 0.0,
                  interactive: bool = False, flow_map: dict[str, str] | None = None,
                  flows_file: str | Path | None = None, action_interval: float = 25.0,
                  action_timeout: float = 60.0, max_action_fail_rate: float = 0.0) -> dict[str, Any]:
    base_url = base_url.rstrip("/")
    fmap = dict(flow_map) if flow_map is not None else dict(DEFAULT_FLOW_MAP)
    fpath = Path(flows_file) if flows_file is not None else DEFAULT_FLOWS_FILE
    if interactive and not fpath.is_file():
        raise FileNotFoundError(f"交互模式缺少流程文件: {fpath}")
    platform_by_id: dict[str, str] = {}
    if interactive or not devices:
        for d in list_devices(base_url, token):
            if d.get("id"):
                platform_by_id[str(d["id"])] = str(d.get("platform") or "")
    if not devices:
        devices = [d["id"] for d in list_devices(base_url, token) if d.get("state") == "ready"]
    if not devices:
        raise RuntimeError("没有可用设备（检查控制面与 token）")
    if iterations <= 0 and duration <= 0:
        raise ValueError("iterations 与 duration 至少一个 > 0")
    action_plan: dict[str, str] = {}
    if interactive:
        for dev in devices:
            flow_name = fmap.get(platform_by_id.get(dev, ""))
            if flow_name:
                action_plan[dev] = flow_name
        if not action_plan:
            raise RuntimeError("交互模式没有匹配到设备平台（检查 --flow-map 与设备 platform）")

    started_at = dt.datetime.now().isoformat(timespec="seconds")
    deadline = (time.monotonic() + duration) if duration > 0 else None
    lock = threading.Lock()
    st: dict[str, Any] = {
        "total": 0, "ok_all": 0, "failed": 0,
        "shot_ms": [], "obs_ms": [], "stream_ms": [],
        "actions": {d: {"runs": 0, "ok": 0, "failed": 0, "ms": [], "errors": []} for d in devices},
        "per_device": {d: {"total": 0, "ok": 0, "failed": 0, "shot_ms": [], "obs_ms": [],
                           "frames": 0, "stream_ms": [], "stream_samples": 0, "stream_fail": 0, "errors": []} for d in devices},
    }
    errors: list[dict[str, Any]] = []
    stop_event = threading.Event()

    def record(device: str, ok: bool, shot_ms: float = 0.0, obs_ms: float = 0.0,
               frames: int = 0, stream_ms: float | None = None, errs: list[str] | None = None) -> None:
        with lock:
            st["total"] += 1
            d = st["per_device"][device]
            d["total"] += 1
            d["ok" if ok else "failed"] += 1
            if ok:
                st["ok_all"] += 1
            else:
                st["failed"] += 1
            if shot_ms:
                st["shot_ms"].append(shot_ms)
                d["shot_ms"].append(shot_ms)
            if obs_ms:
                st["obs_ms"].append(obs_ms)
                d["obs_ms"].append(obs_ms)
            if stream_seconds > 0:
                d["stream_samples"] += 1
                d["frames"] += frames
                if stream_ms is not None:
                    d["stream_ms"].append(stream_ms)
                    st["stream_ms"].append(stream_ms)
                if not frames:
                    d["stream_fail"] += 1
            for e in errs or []:
                if len(d["errors"]) < 10:
                    d["errors"].append(e)
                if len(errors) < 50:
                    errors.append({"device": device, "error": e})

    # 任务队列：每设备执行 iterations 次（若 duration 模式则循环到时间）
    tasks: list[str] = []
    if iterations > 0:
        for _ in range(max(1, iterations)):
            tasks.extend(devices)
    shared_idx = {"i": 0}

    def next_dev() -> str | None:
        with lock:
            if deadline is not None and time.monotonic() >= deadline:
                return None
            if iterations <= 0:
                if not devices:
                    return None
                dev = devices[shared_idx["i"] % len(devices)]
                shared_idx["i"] += 1
                return dev
            if shared_idx["i"] >= len(tasks):
                return None
            dev = tasks[shared_idx["i"]]
            shared_idx["i"] += 1
            return dev

    def worker() -> None:
        client = httpx.Client(timeout=httpx.Timeout(timeout))
        try:
            while True:
                dev = next_dev()
                if dev is None:
                    return
                errs: list[str] = []
                shot_ms = obs_ms = 0.0
                frames = 0
                stream_ms: float | None = None
                # 1) screenshot
                t0 = time.monotonic()
                try:
                    r = client.get(base_url + f"/devices/{dev}/screenshot",
                                   headers={"X-PhoneCtl-Token": token})
                    shot_ms = round((time.monotonic() - t0) * 1000.0, 2)
                    if r.status_code != 200:
                        errs.append(f"screenshot http_{r.status_code}: {r.text[:120]}")
                    elif not (r.content.startswith(PNG_SIG) or r.content[:2] == b"\xff\xd8"):
                        errs.append(f"screenshot bad_image ({len(r.content)}B)")
                except Exception as exc:  # noqa: BLE001
                    errs.append(f"screenshot {type(exc).__name__}: {exc}")
                # 2) observe
                t0 = time.monotonic()
                try:
                    r = client.get(base_url + f"/devices/{dev}/observe",
                                   headers={"X-PhoneCtl-Token": token})
                    obs_ms = round((time.monotonic() - t0) * 1000.0, 2)
                    if r.status_code != 200:
                        errs.append(f"observe http_{r.status_code}: {r.text[:120]}")
                    else:
                        j = r.json()
                        if not isinstance(j, dict) or "device_id" not in j:
                            errs.append("observe invalid_json")
                except Exception as exc:  # noqa: BLE001
                    errs.append(f"observe {type(exc).__name__}: {exc}")
                # 3) stream 采样
                if stream_seconds > 0:
                    frames, _nb, stream_ms, serr = sample_stream(client, base_url, token, dev, stream_seconds)
                    if serr:
                        errs.append(f"stream {serr}")
                record(dev, not errs, shot_ms=shot_ms, obs_ms=obs_ms, frames=frames,
                       stream_ms=stream_ms, errs=errs)
        finally:
            client.close()

    nworkers = min(len(devices), 8) if iterations <= 0 else min(max(1, len(tasks)), 8)
    threads = [threading.Thread(target=worker, daemon=True) for _ in range(max(1, nworkers))]

    def action_worker(dev: str, flow_name: str, aclient: httpx.Client) -> None:
        """每设备一个低频交互线程：跑安全设置流程（tap/swipe/back），结果计入 actions 统计。"""
        header = {"X-PhoneCtl-Token": token}
        while not stop_event.is_set():
            t0 = time.monotonic()
            ok, err, run_id = False, None, None
            try:
                r = aclient.post(base_url + f"/flows/{flow_name}/run",
                                 headers=header, json={"device_id": dev, "flows": str(fpath)})
                if r.status_code != 200:
                    err = f"flow http_{r.status_code}: {r.text[:100]}"
                else:
                    run_id = r.json().get("run_id")
                    deadline2 = t0 + action_timeout
                    while time.monotonic() < deadline2:
                        time.sleep(min(1.0, max(0.05, deadline2 - time.monotonic())))
                        s = aclient.get(base_url + f"/runs/{run_id}", headers=header).json()
                        state = s.get("state")
                        if state in ("done", "failed", "error"):
                            ok = bool(state == "done" and (s.get("result") or {}).get("ok"))
                            if not ok:
                                err = f"flow {state} ok=false run={run_id}"
                            break
                    else:
                        err = f"flow timeout {action_timeout}s run={run_id}"
            except Exception as exc:  # noqa: BLE001
                err = f"flow {type(exc).__name__}: {exc}"
            ms = round((time.monotonic() - t0) * 1000.0, 2)
            with lock:
                a = st["actions"][dev]
                a["runs"] += 1
                a["ok" if ok else "failed"] += 1
                a["ms"].append(ms)
                if err and len(a["errors"]) < 10:
                    a["errors"].append(err)
                if err and len(errors) < 50:
                    errors.append({"device": dev, "error": err})
            wait = action_interval - (time.monotonic() - t0)
            if wait > 0:
                stop_event.wait(wait)

    action_threads: list[threading.Thread] = []
    t0 = time.monotonic()
    if interactive:
        for dev, flow_name in action_plan.items():
            ath = threading.Thread(target=action_worker, args=(dev, flow_name, httpx.Client(timeout=httpx.Timeout(timeout + 30.0))),
                                  daemon=True)
            action_threads.append(ath)
            ath.start()
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    stop_event.set()
    for th in action_threads:
        th.join(timeout=action_timeout + 5.0)
    elapsed = max(1e-6, time.monotonic() - t0)

    per_dev: dict[str, Any] = {}
    for d, v in st["per_device"].items():
        samples = v["stream_samples"]
        a = st["actions"][d]
        per_dev[d] = {
            "total": v["total"], "ok": v["ok"], "failed": v["failed"],
            "shot_p50_ms": pct(v["shot_ms"], 0.5), "shot_p95_ms": pct(v["shot_ms"], 0.95),
            "obs_p50_ms": pct(v["obs_ms"], 0.5), "obs_p95_ms": pct(v["obs_ms"], 0.95),
            "stream_samples": samples, "stream_frames": v["frames"],
            "stream_first_p50_ms": pct(v["stream_ms"], 0.5), "stream_first_p95_ms": pct(v["stream_ms"], 0.95),
            "stream_fail": v["stream_fail"], "errors": v["errors"],
            "action_flow": action_plan.get(d),
            "action_total": a["runs"], "action_ok": a["ok"], "action_failed": a["failed"],
            "action_p50_ms": pct(a["ms"], 0.5), "action_p95_ms": pct(a["ms"], 0.95),
            "action_errors": a["errors"],
        }
    total = st["total"]
    failed = st["failed"]
    fail_rate = (failed / total) if total else 1.0
    stream_p50 = pct(st["stream_ms"], 0.5)
    stream_p95 = pct(st["stream_ms"], 0.95)
    act_total = sum(a["runs"] for a in st["actions"].values())
    act_ok = sum(a["ok"] for a in st["actions"].values())
    act_failed = sum(a["failed"] for a in st["actions"].values())
    act_ms: list[float] = [m for a in st["actions"].values() for m in a["ms"]]
    act_fail_rate = (act_failed / act_total) if act_total else 0.0
    violations: list[str] = []
    if fail_rate > max_fail_rate:
        violations.append(f"fail_rate {fail_rate:.2%} > {max_fail_rate:.2%}")
    if min_fps > 0 and stream_p95 > min_fps:
        violations.append(f"stream_first_frame_p95 {stream_p95}ms > {min_fps}ms")
    if interactive and act_total > 0 and act_fail_rate > max_action_fail_rate:
        violations.append(f"action_fail_rate {act_fail_rate:.2%} > {max_action_fail_rate:.2%}")
    interactive_info = {
        "enabled": bool(interactive),
        "flows_file": str(fpath) if interactive else None,
        "flow_map": fmap if interactive else None,
        "action_interval_s": action_interval if interactive else None,
        "devices": action_plan,
        "total": act_total, "ok": act_ok, "failed": act_failed,
        "fail_rate": round(act_fail_rate, 6),
        "p50_ms": pct(act_ms, 0.5), "p95_ms": pct(act_ms, 0.95),
    }
    report = {
        "mode": "real-interactive" if interactive else "real",
        "interactive": interactive_info,
        "started_at": started_at, "finished_at": dt.datetime.now().isoformat(timespec="seconds"),
        "base_url": base_url, "devices": devices,
        "config": {"iterations": iterations, "duration": duration, "stream_seconds": stream_seconds},
        "total": total, "ok": st["ok_all"], "failed": failed, "fail_rate": round(fail_rate, 6),
        "shot_p50_ms": pct(st["shot_ms"], 0.5), "shot_p95_ms": pct(st["shot_ms"], 0.95),
        "obs_p50_ms": pct(st["obs_ms"], 0.5), "obs_p95_ms": pct(st["obs_ms"], 0.95),
        "stream_first_p50_ms": stream_p50, "stream_first_p95_ms": stream_p95,
        "elapsed_s": round(elapsed, 2),
        "per_device": per_dev, "errors": errors,
        "criteria": {"max_fail_rate": max_fail_rate, "max_stream_first_ms": min_fps,
                     "max_action_fail_rate": max_action_fail_rate},
        "violations": violations, "passed": not violations,
    }
    if out is not None:
        p = Path(out)
        p.mkdir(parents=True, exist_ok=True)
        (p / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        (p / "report.md").write_text(render_md(report), encoding="utf-8")
    return report


def render_md(r: dict[str, Any]) -> str:
    inter = r.get("interactive") or {}
    title = "# 真机只读巡检压测报告（soak-real）" if not inter.get("enabled") else "# 真机交互巡检压测报告（soak-real --interactive）"
    lines = [
        title, "",
        f"- 时间：{r['started_at']} → {r['finished_at']}；控制面 {r['base_url']}",
        f"- 设备：{', '.join(r['devices'])}",
        f"- 配置：iterations={r['config']['iterations']} duration={r['config']['duration']}s "
        f"stream_seconds={r['config']['stream_seconds']}",
    ]
    if inter.get("enabled"):
        lines.append(f"- 交互：每设备每 {inter.get('action_interval_s')}s 跑安全流程 "
                     f"`{Path(inter.get('flows_file') or '').name}`（{inter.get('devices')}），"
                     f"总 {inter.get('total')} 次：成功 {inter.get('ok')} / 失败 {inter.get('failed')}"
                     f"（{inter.get('fail_rate', 0):.2%}），P50/P95={inter.get('p50_ms')}/{inter.get('p95_ms')}ms")
    lines += [
        "- 结果：" + ('✅ 通过' if r['passed'] else '❌ 未达标') + f"；总轮次 {r['total']}，成功 {r['ok']}，失败 {r['failed']}"
        f"（{r['fail_rate']:.2%}），耗时 {r['elapsed_s']}s",
        f"- 总体：screenshot P50/P95={r['shot_p50_ms']}/{r['shot_p95_ms']}ms，"
        f"observe P50/P95={r['obs_p50_ms']}/{r['obs_p95_ms']}ms，流首帧 P50/P95={r['stream_first_p50_ms']}/{r['stream_first_p95_ms']}ms", "",
        "| 设备 | 轮次 | 成功/失败 | 截图 P50/P95 ms | observe P50/P95 ms | 流首帧 P50/P95 ms | 流采样/总帧/失败 |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for d, v in r["per_device"].items():
        lines.append(f"| {d} | {v['total']} | {v['ok']}/{v['failed']} | {v['shot_p50_ms']}/{v['shot_p95_ms']} | "
                     f"{v['obs_p50_ms']}/{v['obs_p95_ms']} | {v['stream_first_p50_ms']}/{v['stream_first_p95_ms']} | "
                     f"{v['stream_samples']}/{v['stream_frames']}/{v['stream_fail']} |")
    if inter.get("enabled"):
        lines += ["", "## 交互动作（tap/swipe 安全流程）", "",
                  "| 设备 | 流程 | 动作次数 | 成功/失败 | P50/P95 ms |", "|---|---|---:|---:|---:|"]
        for d, v in r["per_device"].items():
            if v.get("action_flow"):
                lines.append(f"| {d} | {v['action_flow']} | {v['action_total']} | {v['action_ok']}/{v['action_failed']} | "
                             f"{v['action_p50_ms']}/{v['action_p95_ms']} |")
        acts = [(d, v) for d, v in r["per_device"].items() if v.get("action_flow")]
        if acts:
            lines += ["", "> 交互流程：`profiles/soak-interactive.json` —— 启动系统设置 → 回根页 → 进子页 → 上下滑动 → 返回；"
                          "幂等、不改系统设置、不碰用户 App；每次动作都是完整 run（证据在 runs/<run_id>/）。"]
    if r["violations"]:
        lines += ["", "## 未达标", *[f"- {x}" for x in r["violations"]]]
    if r["errors"]:
        lines += ["", "## 错误样例", *[f"- {e['device']}: {e['error']}" for e in r["errors"][:10]]]
    if not inter.get("enabled"):
        lines += ["", "> 只读操作（screenshot/observe/stream），不发送 tap/swipe/type；真实设备当前界面不被改动。"]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="phone-ctl 真机巡检压测（只读 / 可选交互）")
    ap.add_argument("--base-url", default="http://127.0.0.1:8840")
    ap.add_argument("--token", default="phonectl")
    ap.add_argument("--devices", default=None, help="逗号分隔设备 id；默认取 /devices 中 state=ready")
    ap.add_argument("--iterations", type=int, default=3, help="每设备轮次（0 则按 duration 循环）")
    ap.add_argument("--duration", type=float, default=0.0, help="持续秒数（>0 时与 iterations 任一满足即停）")
    ap.add_argument("--stream-seconds", type=float, default=2.0, help="每轮流采样秒数；0 表示不测流")
    ap.add_argument("--timeout", type=float, default=15.0)
    ap.add_argument("--out", default=None)
    ap.add_argument("--max-fail-rate", type=float, default=0.0)
    ap.add_argument("--max-stream-first-ms", type=float, default=0.0,
                    help="流首帧 P95 上限（ms）；0 不限制")
    ap.add_argument("--interactive", action="store_true",
                    help="开启交互动作线程：每设备按 --action-interval 循环跑安全流程（tap/swipe/back）")
    ap.add_argument("--flow-map", default=None, help="平台→流程名映射，如 android=soak-android,ios=soak-ios")
    ap.add_argument("--flows", default=None, help="交互流程文件（默认 profiles/soak-interactive.json）")
    ap.add_argument("--action-interval", type=float, default=25.0, help="每设备两次交互动作的间隔秒数")
    ap.add_argument("--action-timeout", type=float, default=60.0, help="单次交互流程等待上限（秒）")
    ap.add_argument("--max-action-fail-rate", type=float, default=0.0, help="交互动作失败率上限（默认 0）")
    args = ap.parse_args(argv)
    devices = [x.strip() for x in args.devices.split(",") if x.strip()] if args.devices else None
    flow_map = None
    if args.flow_map:
        flow_map = {}
        for part in args.flow_map.split(","):
            if "=" in part:
                k, v = part.split("=", 1)
                flow_map[k.strip()] = v.strip()
    try:
        rep = run_real_soak(base_url=args.base_url, token=args.token, devices=devices,
                            iterations=args.iterations, duration=args.duration,
                            stream_seconds=args.stream_seconds, timeout=args.timeout, out=args.out,
                            max_fail_rate=args.max_fail_rate, min_fps=args.max_stream_first_ms,
                            interactive=args.interactive, flow_map=flow_map, flows_file=args.flows,
                            action_interval=args.action_interval, action_timeout=args.action_timeout,
                            max_action_fail_rate=args.max_action_fail_rate)
    except Exception as exc:  # noqa: BLE001
        print(f"soak-real 失败: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    print(render_md(rep), end="")
    return 0 if rep["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
