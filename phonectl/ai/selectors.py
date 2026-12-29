"""多设备选择器（M21）：all / group:<名> / ids / single / 字符串设备 id。"""
from __future__ import annotations

from typing import Any

from phonectl.device_groups import group_members, load_store, normalize_store


def _state_groups(state: Any) -> dict[str, Any]:
    cs = getattr(state, "config_store", None)
    if cs is not None:
        return normalize_store(cs.get_json("groups", "master"))
    return load_store(state.cfg.data_root)


class SelectorError(ValueError):
    pass


def device_catalog(state: Any) -> list[dict[str, Any]]:
    state.refresh_devices()
    devs = state.pool.list_devices()
    aliases = _state_groups(state)["aliases"]
    out = []
    for d in devs:
        row = {"id": d.id, "platform": getattr(d, "platform", None),
               "name": getattr(d, "name", None), "state": getattr(d, "state", None)}
        if aliases.get(d.id):
            row["alias"] = aliases[d.id]
        out.append(row)
    return out


def resolve_devices(
    state: Any,
    selector: Any = None,
    *,
    default_ids: list[str] | None = None,
    max_devices: int = 8,
) -> list[str]:
    """把选择器解析为存在的设备 id 列表（去重保序）；超上限/空/未知 id 抛 SelectorError。"""
    catalog = [d["id"] for d in device_catalog(state)]
    known = set(catalog)
    def_ids = [str(x) for x in (default_ids or []) if str(x) in known]
    if len(def_ids) > max_devices:
        raise SelectorError(f"目标设备数 {len(def_ids)} 超过上限 {max_devices}")
    if selector is None or selector == "" or selector == {} or selector == []:
        if def_ids:
            return def_ids
        if catalog:
            return [catalog[0]]
        raise SelectorError("没有已连接设备")
    if isinstance(selector, str):
        s = selector.strip()
        if s in ("default", ""):
            if def_ids:
                return def_ids
            raise SelectorError("没有默认目标设备")
        if s == "all":
            ids = catalog[:]
        elif s.startswith("group:"):
            name = s.split(":", 1)[1]
            ids = _group_ids(state, name, known)
        elif s.startswith("id:"):
            ids = [s.split(":", 1)[1].strip()]
        else:
            ids = [x.strip() for x in s.split(",") if x.strip()]
    elif isinstance(selector, dict):
        mode = str(selector.get("mode") or "").strip().lower()
        if not mode:
            if selector.get("device_ids") is not None:
                mode = "ids"
            elif selector.get("device_id"):
                mode = "single"
            elif selector.get("name"):
                mode = "group"
            elif selector.get("all"):
                mode = "all"
        if mode == "all":
            ids = catalog[:]
        elif mode == "group":
            name = str(selector.get("name") or "").strip()
            if not name:
                raise SelectorError("group 选择器缺少 name")
            ids = _group_ids(state, name, known)
        elif mode == "ids":
            raw = selector.get("device_ids") or []
            if isinstance(raw, str):
                raw = [x.strip() for x in raw.split(",") if x.strip()]
            ids = [str(x) for x in raw]
        elif mode == "single":
            did = str(selector.get("device_id") or "").strip()
            if not did:
                raise SelectorError("single 选择器缺少 device_id")
            ids = [did]
        else:
            raise SelectorError(f"未知 devices 选择器 mode: {mode!r}")
    else:
        raise SelectorError(f"devices 选择器必须为对象或字符串，收到 {type(selector).__name__}")

    out: list[str] = []
    missing: list[str] = []
    for did in ids:
        if did not in known:
            missing.append(did)
            continue
        if did not in out:
            out.append(did)
    if not out:
        detail = f"（未知/离线: {missing}）" if missing else ""
        raise SelectorError(f"没有匹配到的可用设备{detail}")
    if len(out) > max_devices:
        raise SelectorError(f"目标设备数 {len(out)} 超过上限 {max_devices}")
    return out


def _group_ids(state: Any, name: str, known: set[str]) -> list[str]:
    if getattr(state, "config_store", None) is not None:
        store = _state_groups(state)
        members = store["groups"].get(name)
        if members is None:
            raise SelectorError(f"分组不存在: {name}（可用: {list(store['groups']) or '无'}）")
        return [m for m in members if m in known]
    members = group_members(state.cfg.data_root, name)
    if members is None:
        raise SelectorError(f"分组不存在: {name}（可用: {list(load_store(state.cfg.data_root)['groups']) or '无'}）")
    return [m for m in members if m in known]
