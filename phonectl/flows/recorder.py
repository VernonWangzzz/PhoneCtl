"""录制：把手动操作落成 flow 步骤。"""
from __future__ import annotations

from datetime import datetime
from typing import Any


def make_step(kind: str, **kw: Any) -> dict[str, Any]:
    if kind == "tap":
        label = kw.get("label")
        if label:
            return {"op": f"tap {label}"}
        return {"op": f"tapxy {round(kw['x'])} {round(kw['y'])}"}
    if kind == "type":
        return {"op": f"type {kw['text']}"}
    if kind == "swipe":
        return {"op": f"swipe {kw.get('direction', 'up')}"}
    if kind == "launch":
        return {"op": f"launch {kw['bundle']}"}
    if kind == "observe":
        return {"op": "observe"}
    if kind == "back":
        return {"op": "back"}
    if kind == "wait":
        return {"op": f"wait {kw['text']} {kw.get('timeout', 6)}"}
    raise ValueError(f"未知录制动作: {kind}")


class Recorder:
    def __init__(self) -> None:
        self.steps: list[dict[str, Any]] = []
        self.active = False

    def start(self) -> None:
        self.active = True
        self.steps = []

    def record(self, kind: str, **kw: Any) -> None:
        if not self.active:
            return
        self.steps.append(make_step(kind, **kw))

    def stop(self) -> None:
        self.active = False

    def to_flow(self, name: str | None = None) -> dict[str, Any]:
        return {
            "name": name or f"recorded-{datetime.now().strftime('%Y%m%d')}",
            "description": "录制生成",
            "steps": list(self.steps),
        }
