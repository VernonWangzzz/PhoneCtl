"""H5 UI 模板存储（data_root/ui_templates/<id>.json）。"""
from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


class UiTemplateError(ValueError):
    pass


@dataclass
class UiTemplate:
    id: str
    name: str
    html: str
    css: str = ""
    js: str = ""
    width: int = 720
    height: int = 480
    updated_at: float = field(default_factory=time.time)


def _dir(data_root: Path) -> Path:
    d = Path(data_root) / "ui_templates"
    d.mkdir(parents=True, exist_ok=True)
    return d


def validate_id(tid: str) -> str:
    if not _ID_RE.match(tid or ""):
        raise UiTemplateError("模板 id 只能包含字母/数字/下划线/短横线，长度 1–64")
    return tid


def save_template(data_root: Path, tpl: UiTemplate) -> UiTemplate:
    validate_id(tpl.id)
    tpl.updated_at = time.time()
    p = _dir(data_root) / f"{tpl.id}.json"
    p.write_text(json.dumps(asdict(tpl), ensure_ascii=False, indent=2), encoding="utf-8")
    return tpl


def load_template(data_root: Path, tid: str) -> UiTemplate:
    validate_id(tid)
    p = _dir(data_root) / f"{tid}.json"
    if not p.is_file():
        raise KeyError(tid)
    raw: dict[str, Any] = json.loads(p.read_text(encoding="utf-8"))
    return UiTemplate(
        id=str(raw.get("id") or tid),
        name=str(raw.get("name") or tid),
        html=str(raw.get("html") or ""),
        css=str(raw.get("css") or ""),
        js=str(raw.get("js") or ""),
        width=int(raw.get("width") or 720),
        height=int(raw.get("height") or 480),
        updated_at=float(raw.get("updated_at") or 0.0),
    )


def list_templates(data_root: Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for p in sorted(_dir(data_root).glob("*.json")):
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            out.append({"id": raw.get("id") or p.stem, "name": raw.get("name") or p.stem,
                        "width": raw.get("width", 720), "height": raw.get("height", 480),
                        "updated_at": raw.get("updated_at", 0)})
        except Exception:  # noqa: BLE001
            continue
    out.sort(key=lambda x: x.get("updated_at", 0), reverse=True)
    return out


def delete_template(data_root: Path, tid: str) -> bool:
    validate_id(tid)
    p = _dir(data_root) / f"{tid}.json"
    if p.is_file():
        p.unlink()
        return True
    return False
