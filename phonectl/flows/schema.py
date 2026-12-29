"""流程定义：解析（字符串/字典）→ 校验 → Flow 对象。"""
from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

VAR_RE = re.compile(r"\{\{(\w+)\}\}")

# op → 是否需要文字目标
OPS = {
    "launch", "tap", "tapc", "tapn", "tapxy", "type", "wait", "observe",
    "expect", "swipe", "back", "logbox", "dismisslogbox", "sleep", "log",
    "click_text", "click_image",
}


class FlowError(ValueError):
    pass


class Retry(BaseModel):
    times: int = Field(default=0, ge=0, le=5)
    interval: float = Field(default=0.5, ge=0, le=30)


class Step(BaseModel):
    op: str
    args: list[str] = Field(default_factory=list)
    text: str = ""
    note: str = ""
    timeout: float | None = None
    retry: Retry | None = None
    on_error: Literal["fail", "continue"] = "fail"


class Flow(BaseModel):
    name: str
    description: str = ""
    variables: dict[str, str] = Field(default_factory=dict)
    steps: list[Step] = Field(default_factory=list)
    watch: list[str] = Field(default_factory=list)


def parse_step(raw: Any, index: int = 0) -> Step:
    """把 "tapc Add To Cart" 或 {"op": "tapc Add To Cart", "note": "..."} 变成 Step。"""
    if isinstance(raw, Step):
        return raw
    if isinstance(raw, str):
        line, note, extra = raw.strip(), "", {}
    elif isinstance(raw, dict):
        if "op" not in raw:
            raise FlowError(f"step#{index}: 缺少 op")
        line = str(raw["op"]).strip()
        note = str(raw.get("note") or "")
        extra = {k: v for k, v in raw.items() if k not in ("op", "note")}
    else:
        raise FlowError(f"step#{index}: 必须是字符串或对象，收到 {type(raw).__name__}")
    tokens = line.split()
    if not tokens:
        raise FlowError(f"step#{index}: 空步骤")
    op, args = tokens[0], tokens[1:]
    if op not in OPS:
        raise FlowError(f"step#{index}: 未知 op {op!r}（可用: {', '.join(sorted(OPS))}）")
    step = Step(op=op, args=args, text=" ".join(args), note=note)
    if extra:
        try:
            step = Step(**{**step.model_dump(), **extra})
        except ValidationError as exc:
            raise FlowError(f"step#{index}: 字段不合法：{exc.errors()[0].get('msg')}") from exc
    return step


def _refs(step: Step) -> set[str]:
    found: set[str] = set()
    for s in [step.text, *step.args]:
        found.update(VAR_RE.findall(str(s)))
    return found


def parse_flow(data: dict[str, Any], extra_vars: dict[str, str] | None = None) -> Flow:
    if not isinstance(data, dict):
        raise FlowError("flow 必须是 JSON 对象")
    name = str(data.get("name") or "").strip()
    if not name:
        raise FlowError("flow 缺少 name")
    raw_steps = data.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        raise FlowError(f"flow {name}: steps 必须是非空数组")
    steps = [parse_step(s, i + 1) for i, s in enumerate(raw_steps)]
    declared = {str(k): str(v) for k, v in (data.get("variables") or {}).items()}
    allowed = set(declared) | set(extra_vars or {})
    for i, st in enumerate(steps, 1):
        missing = sorted(r for r in _refs(st) if r not in allowed)
        if missing:
            raise FlowError(
                f"step#{i} ({st.op}): 模板变量未声明/未提供: {', '.join('{{%s}}' % m for m in missing)}"
            )
        if st.op == "tapxy":
            vals = st.args[:2]
            if len(vals) < 2 or any(not re.fullmatch(r"-?\d+(\.\d+)?", v) for v in vals):
                raise FlowError(f"step#{i}: tapxy 需要两个数字 x y，收到 {vals!r}")
    return Flow(name=name, description=str(data.get("description") or ""),
                variables=declared, steps=steps,
                watch=[str(w) for w in (data.get("watch") or [])])


def validate_flow(data: dict[str, Any], extra_vars: dict[str, str] | None = None) -> Flow:
    try:
        return parse_flow(data, extra_vars)
    except FlowError:
        raise


def parse_flows_data(raw: Any, extra_vars: dict[str, str] | None = None) -> dict[str, Flow]:
    """解析已加载的 flows JSON 数据（dict）：顶层 key 是流程名，`_说明` 等跳过。"""
    out: dict[str, Flow] = {}
    if not isinstance(raw, dict):
        return out
    for key, val in raw.items():
        if str(key).startswith("_") or not isinstance(val, dict) or "steps" not in val:
            continue
        out[key] = parse_flow({"name": key, **val}, extra_vars)
    return out


def load_flows_file(path: Any, extra_vars: dict[str, str] | None = None) -> dict[str, Flow]:
    """加载 ios-ctl 风格的 flows 文件：顶层 key 是流程名，`_说明` 等跳过。"""
    import json
    from pathlib import Path

    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    return parse_flows_data(raw, extra_vars)
