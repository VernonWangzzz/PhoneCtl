"""审计告警：窗口计数阈值规则 + 冷却（持久化到 audit_alert_state）+ webhook 通知。

规则（JSON 数组）示例：
[
  {"name": "control_auth_failures", "service": "control", "result": "401",
   "threshold": 5, "window_seconds": 300, "cooldown_seconds": 300}
]
- 过滤字段：service / actor_type / actor_id / action / target_id / result（可选，留空=不过滤）
- threshold（默认 5）、window_seconds（默认 300）、cooldown_seconds（默认 300；0=不去重）
- 触发判定：窗口 [now - window_seconds, now] 内匹配事件数 >= threshold；冷却期内不重复触发（记录在库内 `audit_alert_state`，重启不丢）。
- 通知：触发时 POST 一份 JSON 到 webhook（`{source, checked_at, alerts:[...]}`）；发送失败不影响评估结果（在 delivery 中如实回报）。
"""
from __future__ import annotations

import json
import os
import time
import urllib.request
from pathlib import Path
from typing import Any

DEFAULT_THRESHOLD = 5
DEFAULT_WINDOW_SECONDS = 300
DEFAULT_COOLDOWN_SECONDS = 300
FILTER_FIELDS = ("service", "actor_type", "actor_id", "action", "target_id", "result")


class AlertRuleError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def validate_rules(data: Any) -> list[dict[str, Any]]:
    if not isinstance(data, list):
        raise AlertRuleError("bad_rules", "规则需为 JSON 数组")
    out: list[dict[str, Any]] = []
    names: set[str] = set()
    for i, r in enumerate(data):
        if not isinstance(r, dict):
            raise AlertRuleError("bad_rule", f"第 {i} 条规则不是对象")
        name = str(r.get("name") or "").strip()
        if not name:
            raise AlertRuleError("bad_rule", f"第 {i} 条规则缺少 name")
        if name in names:
            raise AlertRuleError("bad_rule", f"规则名重复: {name}")
        names.add(name)
        try:
            threshold = int(r.get("threshold", DEFAULT_THRESHOLD))
            window = int(r.get("window_seconds", DEFAULT_WINDOW_SECONDS))
            cooldown = int(r.get("cooldown_seconds", DEFAULT_COOLDOWN_SECONDS))
        except (TypeError, ValueError) as exc:
            raise AlertRuleError("bad_rule", f"规则 {name} 数值字段非法: {exc}") from exc
        if threshold < 1:
            raise AlertRuleError("bad_rule", f"规则 {name} threshold 需 ≥1")
        if window < 1:
            raise AlertRuleError("bad_rule", f"规则 {name} window_seconds 需 ≥1")
        if cooldown < 0:
            raise AlertRuleError("bad_rule", f"规则 {name} cooldown_seconds 需 ≥0")
        filters = {k: str(r[k]) for k in FILTER_FIELDS if r.get(k) not in (None, "")}
        out.append({"name": name, "threshold": threshold, "window_seconds": window,
                    "cooldown_seconds": cooldown, "filters": filters})
    return out


def load_rules(src: str | Path | None = None) -> list[dict[str, Any]]:
    """加载规则：src 可为 JSON 文本（以 `[` 开头）、文件路径；None 时读 PHONECTL_AUDIT_ALERT_RULES。"""
    raw: Any = src if src is not None else os.environ.get("PHONECTL_AUDIT_ALERT_RULES", "")
    if raw in ("", None):
        return []
    text = str(raw).strip()
    if not text:
        return []
    if not text.startswith(("[", "{")):
        p = Path(text).expanduser()
        if not p.is_file():
            raise AlertRuleError("rules_not_found", f"规则文件不存在: {p}")
        text = p.read_text(encoding="utf-8")
    try:
        data = json.loads(text)
    except Exception as exc:  # noqa: BLE001
        raise AlertRuleError("bad_rules", f"规则不是合法 JSON: {exc}") from exc
    return validate_rules(data)


def evaluate_alerts(store: Any, rules: list[dict[str, Any]], *, now: float | None = None,
                    record: bool = True) -> dict[str, Any]:
    """评估规则（不发送 webhook）。record=True 时写冷却状态（触发记录/冷却期跳过）。"""
    now_f = time.time() if now is None else float(now)
    triggers: list[dict[str, Any]] = []
    suppressed: list[dict[str, Any]] = []
    for rule in rules:
        since = now_f - rule["window_seconds"]
        cnt = store.count(since=since, until=now_f, **rule["filters"])
        if cnt < rule["threshold"]:
            continue
        last = store.get_alert_state(rule["name"]) if record else None
        cd = int(rule.get("cooldown_seconds", DEFAULT_COOLDOWN_SECONDS))
        if record and last is not None and cd > 0 and (now_f - last) < cd:
            suppressed.append({"rule": rule["name"], "count": cnt, "threshold": rule["threshold"],
                               "last_fired_at": last,
                               "cooldown_remaining": round(cd - (now_f - last), 1)})
            continue
        trig = {"rule": rule["name"], "triggered": True, "count": cnt,
                "threshold": rule["threshold"], "window_seconds": rule["window_seconds"],
                "since": since, "until": now_f, "filters": rule["filters"]}
        if record:
            store.set_alert_state(rule["name"], now_f)
        triggers.append(trig)
    return {"ok": True, "checked_at": now_f, "triggers": triggers, "suppressed": suppressed}


def _post_json(url: str, payload: dict[str, Any], timeout: float = 3.0) -> tuple[bool, str]:
    req = urllib.request.Request(
        url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "phonectl-audit-alert"},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - webhook 由运维显式配置
            return 200 <= int(resp.status) < 300, f"HTTP {resp.status}"
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc}"


def dispatch_alerts(result: dict[str, Any], webhook_url: str | None, *, timeout: float = 3.0) -> dict[str, Any]:
    """把本次触发的告警（若有）POST 到 webhook；未触发/未配置返回 sent=0。"""
    if not webhook_url or not result.get("triggers"):
        return {"sent": 0, "failed": 0, "results": []}
    payload = {"source": "phonectl-audit", "checked_at": result["checked_at"], "alerts": result["triggers"]}
    ok, detail = _post_json(webhook_url, payload, timeout=timeout)
    return {"sent": 1 if ok else 0, "failed": 0 if ok else 1, "results": [{"ok": ok, "detail": detail}]}


def check_and_notify(store: Any, rules: list[dict[str, Any]], *, webhook_url: str | None = None,
                     now: float | None = None, record: bool = True, timeout: float = 3.0) -> dict[str, Any]:
    res = evaluate_alerts(store, rules, now=now, record=record)
    res["delivery"] = dispatch_alerts(res, webhook_url, timeout=timeout) if webhook_url else {
        "sent": 0, "failed": 0, "results": []}
    return res
