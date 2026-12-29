#!/usr/bin/env python3
"""HID 真机冒烟：默认只读（status + 截图），--allow-actions 才走安全流程。

用法：
  python3 tools/hid-smoke.py --device <udid> [--json] [--shot out.jpg]
  python3 tools/hid-smoke.py --device <udid> --allow-actions   # Home→设置→通用→关于本机（需 OCR）

安全边界：不会输入密码/验证码、不修改系统设置、不付款；--allow-actions 只做只读导航并返回 Home。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from phonectl.config import default_config  # noqa: E402
from phonectl.devices.drivers.base import DriverError  # noqa: E402
from phonectl.devices.hid_factory import build_hid_driver  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="HID 真机冒烟（默认只读）")
    ap.add_argument("--device", default=None)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--shot", default=None, help="保存一张截图路径")
    ap.add_argument("--allow-actions", action="store_true",
                    help="允许安全导航：Home→设置→通用→关于本机→返回 Home")
    ap.add_argument("--no-ocr-flow", action="store_true", help="allow-actions 时只回 Home+observe，不跑 OCR 导航")
    args = ap.parse_args(argv)

    cfg = default_config()
    cfg.ensure_dirs()
    try:
        drv = build_hid_driver(cfg)
    except DriverError as exc:
        print(f"✘ {exc}", file=sys.stderr)
        return 2
    if drv is None:
        print("✘ 未配置 PHONECTL_HID_DEVICES", file=sys.stderr)
        return 2
    devices = drv.list_devices()
    did = args.device or (devices[0].id if devices else "")
    if not did or did not in {d.id for d in devices}:
        print(f"✘ HID 设备不存在: {did or '(空)'}", file=sys.stderr)
        return 2

    report: dict = {"ok": True, "device_id": did, "steps": []}

    def add(step: str, ok: bool, **kw):
        report["steps"].append({"step": step, "ok": bool(ok), **kw})
        if not ok:
            report["ok"] = False

    try:
        st = drv.refresh_status(did)
        add("status", bool(isinstance(st, dict) and st.get("ok")),
            firmware=st.get("firmware") if isinstance(st, dict) else None,
            mode=st.get("mode") if isinstance(st, dict) else None)
        w, h = drv.screen_size(did)
        add("screen_size", True, width=w, height=h)
        shot_path = Path(args.shot).expanduser() if args.shot else (cfg.data_root / "hid-smoke.jpg")
        shot_path.parent.mkdir(parents=True, exist_ok=True)
        raw = drv.screenshot_jpeg(did, quality=80)
        shot_path.write_bytes(raw)
        add("screenshot", True, path=str(shot_path), bytes=len(raw))

        if args.allow_actions:
            drv.press(did, "home")
            time.sleep(1.0)
            add("home", True)
            shot2 = shot_path.with_name(shot_path.stem + "-home.jpg")
            shot2.write_bytes(drv.screenshot_jpeg(did, quality=80))
            add("home_screenshot", True, path=str(shot2))
            if not args.no_ocr_flow:
                from phonectl.flows.engine import FlowEngine
                from phonectl.flows.schema import Flow, Step
                from phonectl.perceive.factory import build_chain

                flow = Flow(name="hid-smoke", steps=[
                    Step(op="click_text", text="设置"),
                    Step(op="click_text", text="通用"),
                    Step(op="click_text", text="关于本机"),
                    Step(op="expect", text="关于本机"),
                    Step(op="back"),
                ])
                eng = FlowEngine(drv, build_chain(cfg), cfg)
                res = eng.run(did, flow, run_id=f"hid-smoke-{int(time.time())}")
                add("ocr_flow", bool(res.ok), run_id=res.run_id,
                    error=res.error, run_dir=str(cfg.runs_dir / res.run_id))
                try:
                    drv.press(did, "home")
                except Exception:  # noqa: BLE001
                    pass
    except Exception as exc:  # noqa: BLE001
        add("error", False, error=f"{type(exc).__name__}: {exc}")

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(("✔" if report["ok"] else "✘") + f" hid-smoke {did}")
        for s in report["steps"]:
            print(f"  {'✔' if s['ok'] else '✘'} {s['step']} " +
                  (str(s.get("error") or s.get("path") or s.get("mode") or "")))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
