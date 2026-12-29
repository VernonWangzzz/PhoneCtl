"""流程引擎：按步骤执行，每步自动落证据；定位失败不盲点。"""
from __future__ import annotations

import re
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from phonectl.config import Config
from phonectl.devices.drivers.base import Driver
from phonectl.evidence.session import EvidenceSession
from phonectl.flows.schema import VAR_RE, Flow, FlowError, Step
from phonectl.models import LocateResult, Observation, RunResult
from phonectl.perceive.base import LocateError
from phonectl.perceive.chain import PerceiveChain

LOGBOX_TAP = (0.9154, 0.929)  # ios-ctl 实测：LogBox ⊗ 在 402x874 的 (368, 812)

SWIPE_VECTORS = {
    "up": (0.5, 0.72, 0.5, 0.32),
    "down": (0.5, 0.32, 0.5, 0.72),
    "left": (0.8, 0.5, 0.2, 0.5),
    "right": (0.2, 0.5, 0.8, 0.5),
}


class StepFailure(RuntimeError):
    pass


def render(text: str, variables: dict[str, str]) -> str:
    def sub(m: re.Match[str]) -> str:
        key = m.group(1)
        if key not in variables:
            raise FlowError(f"变量 {{{{{key}}}}} 未提供")
        return str(variables[key])

    return VAR_RE.sub(sub, text)


def _is_number(s: str) -> bool:
    return bool(re.fullmatch(r"-?\d+(\.\d+)?", s))


class FlowEngine:
    def __init__(self, driver: Driver, chain: PerceiveChain, cfg: Config):
        self.driver = driver
        self.chain = chain
        self.cfg = cfg

    # ---- 辅助 ----
    def _shot(self, device_id: str, session: EvidenceSession, tag: str) -> tuple[bytes | None, str | None]:
        try:
            png = self.driver.screenshot(device_id)
        except Exception:  # noqa: BLE001
            return None, None
        return png, session.save_shot(png, tag)

    def _has_tree(self) -> bool:
        return bool(getattr(self.driver, "has_tree", True))

    def _locate(
        self, device_id: str, target: str, *, by: str = "auto", obs: Observation | None = None
    ) -> tuple[LocateResult, Observation]:
        if by == "tree" and not self._has_tree():
            raise LocateError("HID 驱动无节点树，不支持按节点(tree)定位；请使用 click_text/OCR/模板")
        if obs is None:
            obs = self.driver.observe(device_id)
        try:
            shot = self.driver.screenshot(device_id)
        except Exception:  # noqa: BLE001
            shot = None
        res = self.chain.locate(obs, shot, target, by=by)
        return res, obs

    def _text_present(self, device_id: str, obs: Observation, target: str) -> bool:
        """屏幕上是否有 target：先查节点树文本，缺失时用 OCR 兜底（RN/自绘页面树常为空）。"""
        if target.casefold() in (obs.screen_text or "").casefold():
            return True
        ocr = next((p for p in self.chain.perceivers if getattr(p, "name", "") == "ocr"), None)
        if ocr is None:
            return False
        try:
            shot = self.driver.screenshot(device_id)
            return ocr.find(obs, shot, target) is not None
        except Exception:  # noqa: BLE001
            return False

    # ---- 执行单个步骤 ----
    def _exec(self, device_id: str, step: Step, variables: dict[str, str], session: EvidenceSession, idx: int) -> dict[str, Any]:
        op = step.op
        args = [render(a, variables) for a in step.args]
        text = render(step.text, variables)
        out: dict[str, Any] = {"ok": True, "verified": None, "detail": "", "locate": None, "screenshot": None, "expect": None}

        if op == "log":
            print(f"  [log] {text}")
            out["detail"] = text
        elif op == "sleep":
            time.sleep(float(args[0]) if args else 1.0)
            out["detail"] = f"sleep {args[0] if args else 1.0}s"
        elif op == "launch":
            bundle = args[0] if args else text
            if not bundle:
                raise StepFailure("launch 缺少 bundle id")
            self.driver.launch(device_id, bundle)
            time.sleep(1.0)
            out["detail"] = f"launch {bundle}"
        elif op in ("tap", "tapc", "tapn", "click_text"):
            res, _obs = self._locate(device_id, text)
            self.driver.tap(device_id, res.bbox.cx, res.bbox.cy)
            out.update(locate=res.model_dump(), verified=True,
                       detail=f"点 {res.text!r}（{res.source}, conf={res.confidence}）")
        elif op == "click_image":
            res, _obs = self._locate(device_id, text, by="template")
            self.driver.tap(device_id, res.bbox.cx, res.bbox.cy)
            out.update(locate=res.model_dump(), verified=True,
                       detail=f"点图 {text}（conf={res.confidence}）")
        elif op == "tapxy":
            x, y = float(args[0]), float(args[1])
            w, h = self.driver.screen_size(device_id)
            if not (0 <= x <= w and 0 <= y <= h):
                raise StepFailure(f"tapxy 越界 ({x},{y}) 不在 0..{w}×0..{h}")
            self.driver.tap(device_id, x / w, y / h)
            out["detail"] = f"tapxy ({x:.0f},{y:.0f}) → 归一化 ({x / w:.3f},{y / h:.3f})"
            out["locate"] = {"text": "", "bbox": {"x": x / w, "y": y / h, "w": 0, "h": 0},
                             "source": "xy", "confidence": 1.0}
        elif op == "type":
            field = bool(args) and args[-1] == "@field"
            if field and not self._has_tree():
                raise StepFailure("type @field 需要节点树找 TextField；HID 无节点树，请先 tap 输入框再 type 文本")
            payload = text
            if field:
                payload = text[: -len("@field")].rstrip() if text.endswith("@field") else " ".join(args[:-1])
                obs = self.driver.observe(device_id)
                target = None
                for n in obs.nodes:
                    if str(n.get("type", "")).lower() in ("textfield", "textview", "searchfield") and n.get("rect"):
                        target = n
                        break
                if target is None:
                    raise StepFailure("type @field：页面上找不到 TextField")
                w, h = obs.width or 0, obs.height or 0
                rect = target["rect"]
                if w and h and isinstance(rect, list) and len(rect) == 4:
                    self.driver.tap(device_id, (rect[0] + rect[2] / 2) / w, (rect[1] + rect[3] / 2) / h)
                    time.sleep(0.4)
                out["detail"] = f"点中 TextField 后输入 {payload!r}"
            self.driver.type_text(device_id, payload)
            if not out["detail"]:
                out["detail"] = f"输入 {payload!r}"
        elif op == "expect":
            obs = self.driver.observe(device_id)
            found = self._text_present(device_id, obs, text)
            out.update(ok=found, verified=found, expect=text,
                       detail=f"期望出现 {text!r} → {'在' if found else '不在'}屏幕文本里")
        elif op == "wait":
            timeout = step.timeout
            target = text
            if args and _is_number(args[-1]):
                timeout = float(args[-1])
                target = " ".join(args[:-1])
            timeout = 6.0 if timeout is None else timeout
            deadline = time.monotonic() + timeout
            found = False
            last_obs: Observation | None = None
            while time.monotonic() <= deadline:
                last_obs = self.driver.observe(device_id)
                if self._text_present(device_id, last_obs, target):
                    found = True
                    break
                time.sleep(0.4)
            out.update(ok=found, verified=found, expect=target,
                       detail=f"等待 {target!r}（{timeout}s）→ {'出现' if found else '超时'}，"
                              f"节点 {len(last_obs.nodes) if last_obs else 0}")
        elif op == "observe":
            obs = self.driver.observe(device_id)
            _bytes, shot = self._shot(device_id, session, f"{idx:02d}-observe")
            out["screenshot"] = shot
            if text:
                found = self._text_present(device_id, obs, text)
                out.update(ok=found, verified=found, expect=text)
            out["detail"] = f"节点 {len(obs.nodes)} 个；文本 {obs.screen_text[:80]!r}"
        elif op == "swipe":
            direction = args[0] if args else "up"
            vec = SWIPE_VECTORS.get(direction)
            if not vec:
                raise StepFailure(f"swipe 方向必须是 {list(SWIPE_VECTORS)}，收到 {direction!r}")
            self.driver.swipe(device_id, *vec)
            out["detail"] = f"swipe {direction}"
        elif op == "back":
            self.driver.press(device_id, "back")
            time.sleep(0.6)
            out["detail"] = "back"
        elif op in ("logbox", "dismisslogbox"):
            obs = self.driver.observe(device_id)
            markers = ("logbox", "warning", "console")
            if any(m in (obs.screen_text or "").casefold() for m in markers):
                self.driver.tap(device_id, *LOGBOX_TAP)
                out.update(verified=True, detail="检测到 LogBox 警告条，点掉 ⊗")
            else:
                out.update(verified=True, detail="未检测到 LogBox → 跳过（不盲点）")
        else:
            raise StepFailure(f"未实现的 op: {op}")
        return out

    # ---- 跑整条流程 ----
    def run(
        self,
        device_id: str,
        flow: Flow,
        variables: dict[str, str] | None = None,
        *,
        run_id: str | None = None,
    ) -> RunResult:
        vars_ = {**flow.variables, **(variables or {})}
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        run_id = run_id or f"{stamp}-{flow.name}-{uuid.uuid4().hex[:6]}"
        out_dir = self.cfg.runs_dir / run_id
        session = EvidenceSession(
            out_dir,
            meta={"run_id": run_id, "flow": flow.name, "device_id": device_id, "watch": flow.watch},
        )
        started = session.meta["started_at"]
        steps_out: list[dict[str, Any]] = []
        ok = True
        error: str | None = None

        for idx, step in enumerate(flow.steps, 1):
            label = step.note or step.text or step.op
            attempts = 1 + (step.retry.times if step.retry else 0)
            last: dict[str, Any] = {"ok": False, "detail": "", "locate": None, "screenshot": None}
            err_text = ""
            for attempt in range(1, attempts + 1):
                try:
                    last = self._exec(device_id, step, vars_, session, idx)
                except Exception as exc:  # noqa: BLE001
                    err_text = f"{type(exc).__name__}: {exc}"
                    last = {"ok": False, "detail": err_text, "locate": None, "screenshot": None}
                    # 失败也留证据（截图）
                    if not last.get("screenshot"):
                        _b, shot = self._shot(device_id, session, f"{idx:02d}-fail")
                        last["screenshot"] = shot
                if last.get("ok"):
                    break
                if attempt < attempts:
                    time.sleep(step.retry.interval if step.retry else 0.5)

            verdict = "ok" if last.get("ok") else "FAIL"
            if verdict == "FAIL" and not last.get("screenshot"):
                _b, shot = self._shot(device_id, session, f"{idx:02d}-fail")
                last["screenshot"] = shot
            entry = session.capture(
                label,
                op=step.op,
                verdict=verdict,
                expect=last.get("expect"),
                detail=last.get("detail"),
                locate=last.get("locate"),
                verified=last.get("verified"),
                screenshot=last.get("screenshot"),
            )
            steps_out.append(entry)
            if not last.get("ok"):
                if (step.on_error if step.on_error else "fail") == "continue":
                    continue
                ok = False
                error = f"step#{idx} {step.op}: {last.get('detail')}"
                break

        session.finalize(ok)
        return RunResult(
            run_id=run_id,
            device_id=device_id,
            flow=flow.name,
            ok=ok,
            steps=steps_out,
            error=error,
            started_at=started,
            finished_at=session.finished_at or session.meta["started_at"],
        )
