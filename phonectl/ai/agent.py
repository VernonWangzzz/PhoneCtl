"""Agent 工具循环：自然语言目标 → 观察/定位/点按/输入 → 证据报告。"""
from __future__ import annotations

import hashlib
import json
import time
import uuid
from datetime import datetime
from typing import Any, Callable

from phonectl.ai.multi import (
    MULTI_TOOL_NAMES,
    MULTI_TOOL_SCHEMAS,
    execute_multi_tool,
)
from phonectl.ai.selectors import SelectorError
from phonectl.evidence.session import EvidenceSession
from phonectl.service import AppState

PROMPT_TEMPLATES: dict[str, str] = {
    "observe_all": "观察所有目标设备当前屏幕，用简短中文汇报每台设备当前在哪个界面/显示什么。",
    "home_all": "把所有目标设备回到桌面首页（可用 broadcast_action press home），然后确认每台结果。",
    "open_settings_all": "在所有目标设备上打开系统设置页面，并汇报每台最终是否停在设置页。",
}

SYSTEM_PROMPT = """你是手机操作 Agent，在真实 iPhone/Android 上替用户完成目标。
你必须通过工具操作，不能凭想象描述屏幕。

规则：
1. 第一步先 observe 看当前屏幕（文本/控件）。
2. 点按优先用 tap_text（按可见文字定位，定位失败会报错且不会点）；只有文字定位不可用时才用 tap_xy。
3. 输入前先确认输入框已聚焦（可 tap_xy 点输入框再 type_text）。
4. 需要等待页面加载时用 wait_text（有界等待），不要连续狂点。
5. 每个工具返回里可能有 error：看错误信息调整；定位失败不要重复同样参数，换 observe 或换目标。
6. 如果目标无法继续（需要密码/验证码/登录/弹窗挡死/找不到元素），直接调用 ask_human 说明原因并停下。
7. 目标完成后，不要再调用工具，直接用一句中文总结做了什么、结果如何。
8. 一次只调用一个工具，最多 12 步。
9. 多设备任务：先用 list_devices 确认设备/分组；用 observe_many / tap_text_many / broadcast_action 批量操作，devices 选择器可指定 {mode:'all'} / {mode:'group',name:'分组名'} / {mode:'ids',device_ids:[...]} / {mode:'single',device_id:'...'}；不传 devices 表示作用于本次全部目标设备。单设备工具（observe/tap_text/tap_xy/swipe/type_text/press）只作用于主设备。
10. dry-run 模式下写操作（tap/swipe/type/press/tap_text_many/broadcast_action）只返回 planned 计划，不会真实执行；此时照常完成规划并汇报。
11. observe 返回的节点包含 type/label/name/value/center：value 是输入框当前内容（判断是否已输入），name 是无障碍标识，center 是归一化点击坐标；优先用 name/center 定位输入框。
12. iOS 短信/新建消息流程：输入收件人后调用 type_text 时带 submit=true（按回车确认收件人，发送按钮才会出现）→ 点击 name=messageBodyField 的正文输入框（用其 center 做 tap_xy）→ type_text 正文（submit 默认 false）→ 确认目标号码和正文无误后点击「发送」；不确定是否要真正发送时先 ask_human 或停下汇报。
13. 如果连续 2 次以上出现相同的工具调用且 observe 结果没有变化，立即调用 ask_human 停止，不要重复点击同一坐标或重复输入同一内容。
14. 需要打开某个 App 时优先调用 launch_app(bundle_id)（地图 com.apple.Maps、信息 com.apple.MobileSMS、设置 com.apple.Preferences、日历 com.apple.mobilecal、相机 com.apple.camera、备忘录 com.apple.mobilenotes），不要点桌面小组件/猜坐标；桌面小组件的无障碍文本可能包含叠放里的其它 App 名称，导致误点。"""


def _schema(name: str, desc: str, props: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {"name": name, "description": desc,
                     "parameters": {"type": "object", "properties": props, "required": required}},
    }


_S = {"type": "string"}
_N = {"type": "number"}
_I = {"type": "integer"}

_BASE_TOOL_SCHEMAS: list[dict[str, Any]] = [
    _schema("observe", "读取当前屏幕文本与控件（节点树），返回 screen_text / nodes / viewport。", {}, []),
    _schema("find", "按文字定位元素（tree→OCR→模板降级），返回 bbox/source/confidence。",
            {"target": {**_S, "description": "要定位的可见文字"}, "by": {**_S, "enum": ["auto", "tree", "ocr", "template"]}}, ["target"]),
    _schema("tap_text", "按文字定位后点按；定位失败返回 error 且不点按。",
            {"target": _S, "by": {**_S, "enum": ["auto", "tree", "ocr", "template"]}}, ["target"]),
    _schema("tap_xy", "按归一化坐标点按（0..1）。", {"x": _N, "y": _N}, ["x", "y"]),
    _schema("swipe", "滑动：起点/终点归一化坐标 + 时长ms。",
            {"x1": _N, "y1": _N, "x2": _N, "y2": _N, "duration_ms": _I}, ["x1", "y1", "x2", "y2"]),
    _schema("type_text", "向当前聚焦输入框输入文本；submit=true 时输入后按回车提交/确认（如确认收件人），默认 false。",
            {"text": _S, "submit": {"type": "boolean", "description": "输入完成后按回车提交/确认，默认 false"}}, ["text"]),
    _schema("wait_text", "等待屏幕出现指定文字（有界）。",
            {"text": _S, "timeout": {**_N, "description": "秒，默认 6"}}, ["text"]),
    _schema("press", "按系统键：home 或 back。", {"key": {**_S, "enum": ["home", "back"]}}, ["key"]),
    _schema("launch_app", "按 bundle id 启动 App（如 com.apple.Maps 地图、com.apple.MobileSMS 信息、"
            "com.apple.Preferences 设置、com.apple.mobilecal 日历）；优先用它而不是点桌面小组件/猜坐标。",
            {"bundle_id": _S}, ["bundle_id"]),
    _schema("ask_human", "无法继续时询问/交给人工，带原因并结束。", {"reason": _S}, ["reason"]),
]

TOOL_SCHEMAS: list[dict[str, Any]] = [*_BASE_TOOL_SCHEMAS, *MULTI_TOOL_SCHEMAS]
TOOL_NAMES = {t["function"]["name"] for t in TOOL_SCHEMAS}


class AskHuman(Exception):
    pass


def _observe_result(obs: Any, max_nodes: int = 60) -> dict[str, Any]:
    """把 Observation 压成模型可用的结构化节点：保留 TextField 的 value/name 与归一化 center。

    旧实现只给 type/label/rect 且硬切 nodes[:60]，会丢掉输入框内容、无障碍标识与键盘按钮，
    导致模型看不到「已输入的收件人」并重复点击同一坐标。
    """
    w = int(obs.width or 0)
    h = int(obs.height or 0)
    items: list[dict[str, Any]] = []
    for n in obs.nodes or []:
        if not isinstance(n, dict):
            continue
        typ = str(n.get("type") or "")
        label = str(n.get("label") or "").strip()
        name = str(n.get("name") or "").strip()
        val_raw = n.get("value")
        val = str(val_raw).strip() if val_raw not in (None, "") else ""
        if not (label or name or val):
            continue
        if "滚动条" in label:
            continue
        if typ == "Other" and not name and not val:
            continue
        # 跳过键盘上的单字符字母/数字键（Return/换行/删除等保留）
        if typ == "Button" and len(label) == 1 and label.isalnum():
            continue
        item: dict[str, Any] = {}
        if typ:
            item["type"] = typ
        if label and label != name:
            item["label"] = label
        if name:
            item["name"] = name
        if val:
            item["value"] = val[:80]
        rect = n.get("rect")
        if w > 0 and h > 0 and isinstance(rect, (list, tuple)) and len(rect) == 4:
            try:
                rx, ry, rw, rh = [float(v) for v in rect]
                item["center"] = [round((rx + rw / 2.0) / w, 4), round((ry + rh / 2.0) / h, 4)]
            except (TypeError, ValueError):
                pass
        items.append(item)
    truncated = max(0, len(items) - max_nodes)
    items = items[:max_nodes]
    out: dict[str, Any] = {
        "screen_text": (obs.screen_text or "")[:1500],
        "nodes": items,
        "viewport": [obs.width, obs.height],
    }
    if truncated:
        out["nodes_truncated"] = truncated
    return out


def execute_tool(
    state: AppState,
    device_id: str,
    name: str,
    args: dict[str, Any],
    *,
    targets: list[str] | None = None,
    dry_run: bool = False,
    max_devices: int = 8,
) -> dict[str, Any]:
    target_ids = list(targets or [device_id])
    if name in MULTI_TOOL_NAMES:
        return execute_multi_tool(state, target_ids, name, args, dry_run=dry_run, max_devices=max_devices)
    if name == "observe":
        obs = state.observe(device_id)
        return _observe_result(obs)
    if name == "find":
        return state.locate(device_id, str(args["target"]), by=str(args.get("by", "auto"))).model_dump()
    if name == "tap_text":
        by = str(args.get("by", "auto"))
        if dry_run:
            res = state.locate(device_id, str(args["target"]), by=by)
            return {"ok": True, "dry_run": True, "planned": "tap_text", "target": str(args["target"]), **res.model_dump()}
        res = state.tap_text(device_id, str(args["target"]), by=by)
        return {"ok": True, **res.model_dump()}
    if name == "tap_xy":
        if dry_run:
            return {"ok": True, "dry_run": True, "planned": "tap_xy",
                    "args": {"x": float(args["x"]), "y": float(args["y"])}}
        state.tap_xy(device_id, float(args["x"]), float(args["y"]), norm=True)
        return {"ok": True}
    if name == "swipe":
        if dry_run:
            return {"ok": True, "dry_run": True, "planned": "swipe", "args": {
                "x1": float(args["x1"]), "y1": float(args["y1"]),
                "x2": float(args["x2"]), "y2": float(args["y2"]),
                "duration_ms": int(args.get("duration_ms", 300))}}
        state.swipe(device_id, float(args["x1"]), float(args["y1"]), float(args["x2"]),
                    float(args["y2"]), int(args.get("duration_ms", 300)), norm=True)
        return {"ok": True}
    if name == "type_text":
        submit = bool(args.get("submit", False))
        if dry_run:
            return {"ok": True, "dry_run": True, "planned": "type_text",
                    "text": str(args["text"]), "submit": submit}
        if submit:
            state.type_text(device_id, str(args["text"]), submit=True)
        else:
            state.type_text(device_id, str(args["text"]))
        return {"ok": True, "submit": submit}
    if name == "wait_text":
        return {"found": state.wait_text(device_id, str(args["text"]),
                                         timeout=float(args.get("timeout", 6)))}
    if name == "press":
        key = str(args.get("key", "home"))
        if dry_run:
            return {"ok": True, "dry_run": True, "planned": "press", "key": key}
        state.driver(device_id).press(device_id, key)
        return {"ok": True, "key": key}
    if name == "launch_app":
        bundle = str(args.get("bundle_id") or "").strip()
        if dry_run:
            return {"ok": True, "dry_run": True, "planned": "launch_app", "bundle_id": bundle}
        state.driver(device_id).launch(device_id, bundle)
        return {"ok": True, "bundle_id": bundle}
    if name == "ask_human":
        raise AskHuman(str(args.get("reason", "")))
    raise ValueError(f"未知工具: {name}（可用: {', '.join(sorted(TOOL_NAMES))}）")


def _estimate_tokens(messages: list[dict[str, Any]], msg: dict[str, Any]) -> int:
    """无 usage 时的粗略估算：字符数/4（含历史消息 + 本次响应）。"""
    prompt_chars = len(json.dumps(messages, ensure_ascii=False))
    resp = {"content": msg.get("content") or "", "tool_calls": msg.get("tool_calls") or []}
    resp_chars = len(json.dumps(resp, ensure_ascii=False))
    return max(1, (prompt_chars + resp_chars) // 4)


def run_agent(
    state: AppState,
    device_id: str,
    goal: str,
    client: Any,
    *,
    max_steps: int = 12,
    on_event: Callable[[dict[str, Any]], None] | None = None,
    targets: list[str] | None = None,
    dry_run: bool = False,
    max_devices: int = 8,
    max_tokens: int = 0,
) -> dict[str, Any]:
    """执行一个自然语言目标；返回 {ok, answer, reason, run_id, steps, report, devices, dry_run, tokens_used}。"""
    def emit(ev: dict[str, Any]) -> None:
        if on_event:
            try:
                on_event(ev)
            except Exception:  # noqa: BLE001
                pass

    target_ids = [str(t) for t in (targets or [device_id])]
    if len(target_ids) > max_devices:
        raise SelectorError(f"目标设备数 {len(target_ids)} 超过上限 {max_devices}")
    if device_id not in target_ids:
        device_id = target_ids[0]

    run_id = f"ai-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}"
    out_dir = state.cfg.runs_dir / run_id
    session = EvidenceSession(out_dir, meta={"run_id": run_id, "flow": "ai-agent",
                                            "device_id": device_id, "devices": target_ids,
                                            "dry_run": bool(dry_run), "goal": goal})
    sys_prompt = SYSTEM_PROMPT
    if dry_run:
        sys_prompt += "\n当前为 dry-run 规划模式：写操作只返回 planned，不会真实点击/输入/按键。"
    if len(target_ids) > 1:
        sys_prompt += f"\n本次目标设备集合（{len(target_ids)} 台）: {json.dumps(target_ids, ensure_ascii=False)}；主设备是 {device_id}。"
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": goal},
    ]
    steps_used = 0
    tokens_used = 0
    answer = ""
    ok = False
    reason: str | None = None
    recent: list[tuple[str, str]] = []  # (指纹, 工具名) 用于检测重复循环

    for step in range(1, max_steps + 1):
        steps_used = step
        try:
            msg = client.chat_completion(messages, tools=TOOL_SCHEMAS)
        except Exception as exc:  # noqa: BLE001
            reason = f"llm_error: {type(exc).__name__}: {exc}"
            emit({"type": "error", "reason": reason})
            break
        usage = msg.get("_usage") if isinstance(msg, dict) else None
        if isinstance(usage, dict) and usage:
            step_tokens = int(usage.get("total_tokens") or
                              ((usage.get("prompt_tokens") or 0) + (usage.get("completion_tokens") or 0)))
            if step_tokens <= 0:
                step_tokens = _estimate_tokens(messages, msg)
        else:
            step_tokens = _estimate_tokens(messages, msg)
        tokens_used += max(0, step_tokens)
        calls = msg.get("tool_calls") or []
        content = msg.get("content") or ""
        if not calls:
            answer = str(content).strip()
            ok = True
            session.capture("final", op="ai", verdict="ok", detail=answer[:200])
            emit({"type": "answer", "content": answer})
            break
        if max_tokens and tokens_used > max_tokens:
            reason = f"token_budget_exceeded: {tokens_used} > {max_tokens}"
            session.capture("budget_exhausted", op="ai", verdict="FAIL", detail=reason)
            emit({"type": "error", "reason": reason})
            break
        if content:
            emit({"type": "assistant", "content": content})
        messages.append({"role": "assistant", "content": content, "tool_calls": calls})
        stop = False
        for call in calls:
            fn = (call.get("function") or {})
            name = str(fn.get("name") or "")
            raw_args = fn.get("arguments") or "{}"
            try:
                args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            except Exception:  # noqa: BLE001
                args = {}
            if name not in TOOL_NAMES:
                result: dict[str, Any] = {"error": f"unknown_tool: {name}；可用: {sorted(TOOL_NAMES)}"}
            else:
                try:
                    result = execute_tool(state, device_id, name, args,
                                          targets=target_ids, dry_run=dry_run, max_devices=max_devices)
                except AskHuman as exc:
                    reason = f"need_human: {exc}"
                    session.capture("ask_human", op="ai", verdict="warn", detail=reason[:200])
                    emit({"type": "ask_human", "reason": reason})
                    stop = True
                    result = {"ok": False, "waiting_human": True, "reason": reason}
                    messages.append({"role": "tool", "tool_call_id": call.get("id", ""),
                                     "content": json.dumps(result, ensure_ascii=False)})
                    break
                except Exception as exc:  # noqa: BLE001
                    result = {"error": f"{type(exc).__name__}: {exc}"}
            locate = None
            if isinstance(result, dict) and isinstance(result.get("bbox"), dict):
                locate = result
            shot = None
            if "error" in (result if isinstance(result, dict) else {}):
                try:
                    shot = session.save_shot(state.screenshot(device_id), f"{step:02d}-{name}")
                except Exception:  # noqa: BLE001
                    shot = None
            detail = json.dumps(result, ensure_ascii=False)[:300]
            session.capture(f"{name} {args}".strip()[:80], op=f"ai:{name}",
                            verdict="FAIL" if isinstance(result, dict) and "error" in result else "ok",
                            detail=detail, locate=locate, screenshot=shot)
            messages.append({"role": "tool", "tool_call_id": call.get("id", ""),
                             "content": json.dumps(result, ensure_ascii=False)[:8000]})
            emit({"type": "tool", "name": name, "args": args,
                  "ok": not (isinstance(result, dict) and "error" in result), "result": result})
            fp = hashlib.sha1(
                json.dumps({"name": name, "args": args, "result": result},
                           ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
            ).hexdigest()
            recent.append((fp, name))
            cycle = False
            for period in (2, 3):
                if len(recent) >= period * 2:
                    tail = recent[-period:]
                    prev = recent[-period * 2:-period]
                    if tail == prev and any(t[1] != "observe" for t in tail):
                        cycle = True
                        break
            if cycle:
                reason = "stuck_repeating: 检测到重复的工具调用循环（同类调用与结果重复），已停止"
                session.capture("stuck_repeating", op="ai", verdict="FAIL", detail=reason)
                emit({"type": "error", "reason": reason})
                stop = True
                break
        if stop:
            break
    else:
        reason = reason or f"max_steps({max_steps}) 用完仍未结束"
        session.capture("max_steps", op="ai", verdict="FAIL", detail=reason)

    # 多设备：为每台设备保留最终截图证据
    if len(target_ids) > 1:
        for did in target_ids:
            try:
                shot_bytes = state.screenshot(did)
                shot = session.save_shot(shot_bytes, f"final-{did.replace('/', '_')[:24]}")
                session.capture(f"final screenshot {did}", op="ai:evidence", verdict="ok",
                                detail=did, screenshot=shot)
            except Exception as exc:  # noqa: BLE001
                session.capture(f"final screenshot {did}", op="ai:evidence", verdict="warn",
                                detail=f"{type(exc).__name__}: {exc}")

    session.finalize(ok)
    if not ok and reason is None:
        reason = "未结束"
    return {
        "ok": ok,
        "answer": answer,
        "reason": reason,
        "run_id": run_id,
        "steps": steps_used,
        "report": str(out_dir / "report.md"),
        "messages": messages,
        "devices": target_ids,
        "dry_run": bool(dry_run),
        "tokens_used": tokens_used,
    }
