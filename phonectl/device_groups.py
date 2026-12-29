"""设备别名与持久化分组（data_root/groups.json）。

结构：{"aliases": {"<device_id>": "<alias>"}, "groups": {"<name>": ["<device_id>", ...]}}
"""
from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path
from typing import Any

_NAME_RE = re.compile(r"^[A-Za-z0-9_\-\u4e00-\u9fff]{1,32}$")
_LOCK = threading.Lock()


class GroupError(ValueError):
    pass


def _path(data_root: Path) -> Path:
    return Path(data_root) / "groups.json"


def _empty() -> dict[str, Any]:
    return {"aliases": {}, "groups": {}, "updated_at": 0.0}


def normalize_store(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return _empty()
    aliases = raw.get("aliases") if isinstance(raw.get("aliases"), dict) else {}
    groups = raw.get("groups") if isinstance(raw.get("groups"), dict) else {}
    clean_groups: dict[str, list[str]] = {}
    for k, v in groups.items():
        if isinstance(k, str) and _NAME_RE.match(k) and isinstance(v, list):
            clean_groups[k] = [str(x) for x in v if isinstance(x, str)]
    return {
        "aliases": {str(k): str(v) for k, v in aliases.items() if isinstance(v, str) and v},
        "groups": clean_groups,
        "updated_at": float(raw.get("updated_at") or 0.0),
    }


def load_store(data_root: Path) -> dict[str, Any]:
    p = _path(data_root)
    with _LOCK:
        if not p.is_file():
            return _empty()
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return _empty()
    return normalize_store(raw)


def with_alias(store: dict[str, Any], device_id: str, alias: str) -> dict[str, Any]:
    did = (device_id or "").strip()
    if not did:
        raise GroupError("device_id 为空")
    val = (alias or "").strip()
    if len(val) > 40:
        raise GroupError("别名最长 40 字符")
    out = normalize_store(store)
    if val:
        out["aliases"][did] = val
    else:
        out["aliases"].pop(did, None)
    out["updated_at"] = time.time()
    return out


def with_group(store: dict[str, Any], name: str, device_ids: list[str], append: bool = False) -> dict[str, Any]:
    validate_group_name(name)
    ids = []
    for x in device_ids:
        s = str(x).strip()
        if s and s not in ids:
            ids.append(s)
    out = normalize_store(store)
    if append:
        cur = out["groups"].get(name, [])
        for x in ids:
            if x not in cur:
                cur.append(x)
        ids = cur
    if not ids and not append:
        raise GroupError("分组至少需要 1 台设备")
    out["groups"][name] = ids
    out["updated_at"] = time.time()
    return out


def without_group(store: dict[str, Any], name: str) -> tuple[dict[str, Any], bool]:
    validate_group_name(name)
    out = normalize_store(store)
    if name not in out["groups"]:
        return out, False
    out["groups"].pop(name, None)
    out["updated_at"] = time.time()
    return out, True


def _save_store(data_root: Path, store: dict[str, Any]) -> dict[str, Any]:
    store["updated_at"] = time.time()
    p = _path(data_root)
    with _LOCK:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(store, ensure_ascii=False, indent=2), encoding="utf-8")
    return store


def set_alias(data_root: Path, device_id: str, alias: str) -> dict[str, Any]:
    return _save_store(data_root, with_alias(load_store(data_root), device_id, alias))


def validate_group_name(name: str) -> str:
    if not _NAME_RE.match(name or ""):
        raise GroupError("分组名只能包含字母/数字/下划线/短横线/中文，长度 1–32")
    return name


def set_group(data_root: Path, name: str, device_ids: list[str], append: bool = False) -> dict[str, Any]:
    return _save_store(data_root, with_group(load_store(data_root), name, device_ids, append=append))


def delete_group(data_root: Path, name: str) -> bool:
    store, removed = without_group(load_store(data_root), name)
    if not removed:
        return False
    _save_store(data_root, store)
    return True


def group_members(data_root: Path, name: str) -> list[str] | None:
    store = load_store(data_root)
    members = store["groups"].get(name)
    return list(members) if members is not None else None
