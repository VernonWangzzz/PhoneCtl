"""两次 run 的差异：步骤覆盖（新增/缺失/结果变化）。"""
from __future__ import annotations

from typing import Any

from phonectl.evidence.session import load_run


def _steps(doc: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for e in doc.get("entries") or []:
        key = f"{e.get('index')}:{e.get('op')}:{e.get('label')}"
        out[key] = e
    return out


def diff_runs(doc_a: dict[str, Any], doc_b: dict[str, Any]) -> dict[str, Any]:
    a, b = _steps(doc_a), _steps(doc_b)
    only_a = sorted(k for k in a if k not in b)
    only_b = sorted(k for k in b if k not in a)
    changed = []
    for k in sorted(set(a) & set(b)):
        va, vb = a[k].get("verdict"), b[k].get("verdict")
        la, lb = a[k].get("locate"), b[k].get("locate")
        if va != vb or la != lb:
            changed.append({"step": k, "verdict": [va, vb], "locate": [la, lb]})
    return {
        "a": {"run_id": (doc_a.get("meta") or {}).get("run_id"), "steps": len(a)},
        "b": {"run_id": (doc_b.get("meta") or {}).get("run_id"), "steps": len(b)},
        "only_a": only_a,
        "only_b": only_b,
        "changed": changed,
    }


def render_diff_markdown(result: dict[str, Any]) -> str:
    lines = [
        f"# run diff · {result['a']['run_id']} → {result['b']['run_id']}",
        "",
        f"- 仅 A 有: {len(result['only_a'])} 步",
        f"- 仅 B 有: {len(result['only_b'])} 步",
        f"- 变化: {len(result['changed'])} 步",
    ]
    for k in result["only_a"]:
        lines.append(f"- - {k}")
    for k in result["only_b"]:
        lines.append(f"- + {k}")
    for c in result["changed"]:
        lines.append(f"- ~ {c['step']} verdict={c['verdict']}")
    return "\n".join(lines) + "\n"


def diff_paths(path_a: str | Any, path_b: str | Any) -> dict[str, Any]:
    return diff_runs(load_run(path_a), load_run(path_b))
