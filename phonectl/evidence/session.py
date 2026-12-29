"""证据：一次 run = 一个目录（run.json / report.md / shots/），每步自动落盘。"""
from __future__ import annotations

import json
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

SCHEMA = "phonectl.run.v1"


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


class EvidenceSession:
    def __init__(self, out_dir: Path | str, meta: dict[str, Any] | None = None):
        self.out = Path(out_dir)
        self.out.mkdir(parents=True, exist_ok=True)
        self.shots_dir = self.out / "shots"
        self.shots_dir.mkdir(exist_ok=True)
        self.entries: list[dict[str, Any]] = []
        self.shots = 0
        self.meta: dict[str, Any] = {"schema": SCHEMA, "started_at": now_iso()}
        self.meta.update(meta or {})
        self.finished_at: str | None = None

    def save_shot(self, png: bytes | Path, tag: str = "shot") -> str | None:
        if not png:
            return None
        try:
            self.shots += 1
            safe = "".join(c if c.isalnum() or c in "-_" else "-" for c in tag)[:32] or "shot"
            target = self.shots_dir / f"{self.shots:02d}-{safe}.png"
            if isinstance(png, Path):
                if not png.exists():
                    return None
                shutil.copyfile(png, target)
            else:
                target.write_bytes(png)
            return str(target.relative_to(self.out))
        except Exception:  # noqa: BLE001
            return None

    def capture(
        self,
        label: str,
        *,
        op: str = "",
        verdict: str = "ok",
        expect: str | None = None,
        detail: str | None = None,
        locate: dict[str, Any] | None = None,
        verified: bool | None = None,
        screenshot: str | None = None,
        extra: dict[str, Any] | None = None,
        persist: bool = True,
    ) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "index": len(self.entries) + 1,
            "label": label,
            "op": op,
            "at": now_iso(),
            "verdict": verdict,
            "expect": expect,
            "detail": detail,
            "verified": verified,
            "locate": locate,
            "screenshot": screenshot,
        }
        if extra:
            entry.update(extra)
        self.entries.append(entry)
        if persist:
            self.write_json()
            (self.out / "report.md").write_text(self.render_markdown(), encoding="utf-8")
        return entry

    def finalize(self, ok: bool) -> None:
        self.finished_at = now_iso()
        self.meta["ok"] = ok
        self.meta["finished_at"] = self.finished_at
        self.write_json()
        (self.out / "report.md").write_text(self.render_markdown(), encoding="utf-8")

    def write_json(self) -> Path:
        path = self.out / "run.json"
        payload = {"schema": SCHEMA, "meta": self.meta, "entries": self.entries}
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        return path

    def render_markdown(self) -> str:
        m = self.meta
        lines = [
            f"# {m.get('flow') or 'run'} · {m.get('device_id') or ''}",
            "",
            f"- run_id: `{m.get('run_id')}`",
            f"- 时间: {m.get('started_at')} → {m.get('finished_at') or '进行中'}",
            f"- 结果: {'✅ 通过' if m.get('ok', True) else '❌ 失败'}",
        ]
        if m.get("devices"):
            lines.append(f"- 设备集合: {', '.join(str(x) for x in m.get('devices') or [])}")
        if m.get("dry_run"):
            lines.append("- 模式: dry-run（只规划，未真实点击/输入/按键）")
        lines += [
            "",
            "| # | 步骤 | op | 结果 | 说明 | 截图 |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        for e in self.entries:
            detail = (e.get("detail") or "").replace("|", "\\|")[:120]
            shot = f"`{e['screenshot']}`" if e.get("screenshot") else ""
            lines.append(
                f"| {e['index']} | {str(e.get('label') or '').replace('|', '/')[:40]} | "
                f"{e.get('op') or ''} | {e.get('verdict')} | {detail} | {shot} |"
            )
        fails = [e for e in self.entries if e.get("verdict") == "FAIL"]
        if fails:
            lines += ["", "## 失败步骤", ""]
            for e in fails:
                lines.append(f"- #{e['index']} {e.get('label')}: {e.get('detail')}")
        return "\n".join(lines) + "\n"


def load_run(path: str | Path) -> dict[str, Any]:
    p = Path(path)
    if p.is_dir():
        p = p / "run.json"
    return json.loads(p.read_text(encoding="utf-8"))
