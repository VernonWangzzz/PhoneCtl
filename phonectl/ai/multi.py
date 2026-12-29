"""多设备 AI 工具（M21）：list_devices / observe_many / tap_text_many / broadcast_action。"""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from phonectl.ai.selectors import SelectorError, device_catalog, resolve_devices
from phonectl.device_groups import load_store

_S = {"type": "string"}
_N = {"type": "number"}
_I = {"type": "integer"}
_B = {"type": "boolean"}

SELECTOR_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": "设备选择器；省略=当前目标设备集合。{mode:'all'} 全部 / {mode:'group',name:'分组名'} 已保存分组 / "
                   "{mode:'ids',device_ids:[...]} 指定多个 / {mode:'single',device_id:'...'} 单台",
    "properties": {
        "mode": {**_S, "enum": ["all", "group", "ids", "single"]},
        "name": _S,
        "device_id": _S,
        "device_ids": {"type": "array", "items": {"type": "string"}},
    },
}


def _schema(name: str, desc: str, props: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "function",
            "function": {"name": name, "description": desc,
                         "parameters": {"type": "object", "properties": props, "required": required}}}


MULTI_TOOL_SCHEMAS: list[dict[str, Any]] = [
    _schema("list_devices",
            "列出所有设备（id/平台/名称/别名/状态）与已保存分组。多设备任务开始先用它确认设备。", {}, []),
    _schema("observe_many", "读取多台目标设备当前屏幕文本/控件数量/视口（只读，安全）。",
            {"devices": SELECTOR_SCHEMA}, []),
    _schema("tap_text_many", "在每台目标设备上按可见文字定位并点按；任一台定位失败不会盲点，会返回该台 error。",
            {"target": _S, "by": {**_S, "enum": ["auto", "tree", "ocr", "template"]},
             "devices": SELECTOR_SCHEMA}, ["target"]),
    _schema("broadcast_action",
            "向多台目标设备广播同一动作：tap {x,y,norm?} / swipe {x1,y1,x2,y2,duration_ms?} / type {text} / press {key:home|back}。",
            {"action": {**_S, "enum": ["tap", "swipe", "type", "press"]},
             "x": _N, "y": _N, "norm": _B,
             "x1": _N, "y1": _N, "x2": _N, "y2": _N, "duration_ms": _I,
             "text": _S, "key": {**_S, "enum": ["home", "back"]},
             "jitter_ms": _I, "devices": SELECTOR_SCHEMA}, ["action"]),
]
MULTI_TOOL_NAMES = {t["function"]["name"] for t in MULTI_TOOL_SCHEMAS}


def _resolve(state: Any, targets: list[str], args: dict[str, Any], max_devices: int) -> list[str]:
    sel = args.get("devices")
    if isinstance(sel, (dict, list)) and not sel:
        sel = None
    return resolve_devices(state, sel, default_ids=targets, max_devices=max_devices)


def execute_multi_tool(
    state: Any,
    targets: list[str],
    name: str,
    args: dict[str, Any],
    *,
    dry_run: bool = False,
    max_devices: int = 8,
) -> dict[str, Any]:
    if name == "list_devices":
        selected = set(targets)
        devices = device_catalog(state)
        for d in devices:
            d["selected"] = d["id"] in selected
        store = load_store(state.cfg.data_root)
        return {"devices": devices, "selected": list(targets),
                "aliases": store["aliases"], "groups": store["groups"]}
    if name == "observe_many":
        ids = _resolve(state, targets, args, max_devices)

        def one(did: str) -> dict[str, Any]:
            try:
                obs = state.observe(did)
                return {"device_id": did, "ok": True,
                        "screen_text": (obs.screen_text or "")[:1500],
                        "nodes_count": len(obs.nodes or []),
                        "viewport": [obs.width, obs.height]}
            except Exception as exc:  # noqa: BLE001
                return {"device_id": did, "ok": False, "error": f"{type(exc).__name__}: {exc}"}

        with ThreadPoolExecutor(max_workers=min(4, len(ids))) as pool:
            results = list(pool.map(one, ids))
        return {"devices": results, "total": len(results),
                "ok": sum(1 for r in results if r["ok"]),
                "failed": sum(1 for r in results if not r["ok"])}
    if name == "tap_text_many":
        target = str(args.get("target") or "").strip()
        if not target:
            raise ValueError("tap_text_many 缺少 target")
        by = str(args.get("by", "auto"))
        ids = _resolve(state, targets, args, max_devices)

        def one_tap(did: str) -> dict[str, Any]:
            try:
                if dry_run:
                    loc = state.locate(did, target, by=by)
                    return {"device_id": did, "ok": True, "dry_run": True, "planned": "tap_text",
                            "target": target, **loc.model_dump()}
                res = state.tap_text(did, target, by=by)
                return {"device_id": did, "ok": True, **res.model_dump()}
            except Exception as exc:  # noqa: BLE001
                return {"device_id": did, "ok": False, "error": f"{type(exc).__name__}: {exc}"}

        with ThreadPoolExecutor(max_workers=min(4, len(ids))) as pool:
            results = list(pool.map(one_tap, ids))
        ok = sum(1 for r in results if r["ok"])
        return {"target": target, "by": by, "dry_run": bool(dry_run), "total": len(results),
                "ok": ok, "failed": len(results) - ok, "results": results}
    if name == "broadcast_action":
        action = str(args.get("action") or "").strip()
        if action not in ("tap", "swipe", "type", "press"):
            raise ValueError("broadcast_action action 必须是 tap/swipe/type/press")
        ids = _resolve(state, targets, args, max_devices)
        params = {k: args[k] for k in ("x", "y", "norm", "x1", "y1", "x2", "y2", "duration_ms", "text", "key")
                  if k in args and args[k] is not None}
        if dry_run:
            return {"action": action, "dry_run": True, "planned": params, "total": len(ids),
                    "ok": len(ids), "failed": 0,
                    "results": [{"device_id": did, "ok": True, "dry_run": True, "planned": action} for did in ids]}
        if action == "press":
            key = str(params.get("key") or "home")

            def one_press(did: str) -> dict[str, Any]:
                try:
                    state.driver(did).press(did, key)
                    return {"device_id": did, "ok": True, "key": key}
                except Exception as exc:  # noqa: BLE001
                    return {"device_id": did, "ok": False, "error": f"{type(exc).__name__}: {exc}"}

            with ThreadPoolExecutor(max_workers=min(4, len(ids))) as pool:
                results = list(pool.map(one_press, ids))
            ok = sum(1 for r in results if r["ok"])
            return {"action": "press", "key": key, "total": len(results), "ok": ok,
                    "failed": len(results) - ok, "results": results}
        jitter = int(args.get("jitter_ms", 0) or 0)
        out = state.broadcast_action(ids, action, params, jitter_ms=jitter, max_workers=4)
        out["dry_run"] = False
        return out
    raise ValueError(f"未知多设备工具: {name}（可用: {', '.join(sorted(MULTI_TOOL_NAMES))}）")


def dumps(o: Any) -> str:
    return json.dumps(o, ensure_ascii=False)
