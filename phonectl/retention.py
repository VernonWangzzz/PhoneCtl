"""runs 目录保留策略：默认保留 30 天，超期归档/清理（先写 manifest 再删）。"""
from __future__ import annotations

import json
import shutil
import time
from pathlib import Path
from typing import Any


def prune_runs(runs_dir: Path | str, max_age_days: int = 30, *, dry_run: bool = False) -> list[dict[str, Any]]:
    root = Path(runs_dir)
    if not root.is_dir() or max_age_days <= 0:
        return []
    cutoff = time.time() - max_age_days * 86400
    removed: list[dict[str, Any]] = []
    for entry in sorted(root.iterdir()):
        if not entry.is_dir():
            continue
        try:
            st = entry.stat()
        except OSError:
            continue
        if st.st_mtime >= cutoff:
            continue
        rec = {"run_id": entry.name, "mtime": int(st.st_mtime), "bytes": _dir_size(entry)}
        removed.append(rec)
        if not dry_run:
            try:
                shutil.rmtree(entry)
            except OSError as exc:
                rec["error"] = str(exc)
    if removed and not dry_run:
        manifest = root / "prune-manifest.jsonl"
        with manifest.open("a", encoding="utf-8") as fh:
            for rec in removed:
                fh.write(json.dumps({**rec, "pruned_at": int(time.time())}, ensure_ascii=False) + "\n")
    return removed


def _dir_size(path: Path) -> int:
    total = 0
    for p in path.rglob("*"):
        try:
            if p.is_file():
                total += p.stat().st_size
        except OSError:
            continue
    return total
