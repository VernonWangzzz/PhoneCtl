"""定时任务触发分发：flow 记录跑流程；ai 记录跑自然语言 AI Agent（可选 dry-run）。"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any


def _tenant_schedule_guard(
    rec: dict[str, Any], tenant_store: Any
) -> Any:
    """租户定时任务（name=tenant-<tid>-<rest>）的归属/配额校验；通过返回 None，否则返回失败结果。"""
    import re as _re
    from types import SimpleNamespace

    m = _re.match(r"^tenant-(t_[0-9a-fA-F]+)-", str(rec.get("name") or ""))
    if not m:
        return None
    tid = m.group(1)

    def fail(code: str) -> SimpleNamespace:
        return SimpleNamespace(run_id=None, ok=False, error=code)

    if tenant_store is None:
        return fail("tenant_store_required_for_tenant_schedule（设置 PHONECTL_TENANT_DB 后调度器才能执行租户任务）")
    t = tenant_store.get_tenant(tid)
    if t is None:
        return fail("tenant_not_found")
    if t.get("disabled"):
        return fail("tenant_disabled")
    if t.get("expired"):
        return fail("tenant_expired")
    bound = set(tenant_store.list_tenant_devices(tid))
    kind = str(rec.get("kind") or "flow")
    if kind == "flow":
        did = rec.get("device_id")
        if not did:
            return fail("tenant_schedule_requires_device_id")
        if str(did) not in bound:
            return fail("device_forbidden")
    else:
        p = rec.get("payload") or {}
        sel = p.get("devices")
        ids: list[str] = []
        if isinstance(sel, dict) and sel.get("mode") == "ids":
            ids = [str(x) for x in (sel.get("device_ids") or [])]
        elif isinstance(sel, dict) and sel.get("mode") == "single":
            ids = [str(sel.get("device_id"))] if sel.get("device_id") else []
        elif isinstance(sel, str) and sel and sel.strip() != "all" and not sel.startswith("group:"):
            ids = [x.strip() for x in sel.split(",") if x.strip()]
        else:
            return fail("tenant_schedule_requires_explicit_devices")
        if not ids:
            return fail("tenant_schedule_requires_explicit_devices")
        if any(i not in bound for i in ids):
            return fail("device_forbidden")
    allowed, q = tenant_store.check_task_allowed(tid, extra_tasks=1)
    if not allowed:
        return fail(f"quota_exceeded（已用 {q['used']}/{q['limit']}，请求 {q['requested']}）")
    tenant_store.record_usage(tid, tasks=1)
    return None


def _load_cfg_flows(cfg: Any, key: str) -> dict[str, Any]:
    """集群模式下从 ConfigStore 读取共享 flows（rec.flows = "cfg:flows:<key>"）。"""
    from phonectl.config_store import ConfigStore
    from phonectl.db import open_db

    db = open_db(str(cfg.data_root / "scheduler-config.db"))
    try:
        cs = ConfigStore(db)
        raw = cs.get_json("flows", key)
        return raw if isinstance(raw, dict) else {}
    finally:
        db.close()


def fire_schedule(
    cfg: Any,
    rec: dict[str, Any],
    *,
    ai_state: Any = None,
    ai_client: Any = None,
    ai_llm_config: Any = None,
    tenant_store: Any = None,
    skip_lease: bool = False,
) -> Any:
    """触发定时任务。租户任务执行前：并发租约（SQLite，可用 skip_lease 跳过由调用方持有）→ 归属/日配额守卫。"""
    import os as _os
    import re as _re

    lease_id: str | None = None
    keeper: Any = None
    if tenant_store is not None and not skip_lease:
        m = _re.match(r"^tenant-(t_[0-9a-fA-F]+)-", str(rec.get("name") or ""))
        if m:
            from services.cloud.tenant_store import LeaseKeeper

            ttl = float(_os.environ.get("PHONECTL_TENANT_LEASE_TTL", "900"))
            acq = tenant_store.acquire_lease(m.group(1), kind="schedule", ttl=ttl)
            if not acq.get("ok"):
                code = str(acq.get("code") or "error")
                if code == "concurrency_limit_reached":
                    code = f"concurrency_limit_reached（活跃 {acq.get('active')}/{acq.get('limit')}）"
                if code == "disabled":
                    code = "tenant_disabled"
                elif code == "expired":
                    code = "tenant_expired"
                elif code == "not_found":
                    code = "tenant_not_found"
                return SimpleNamespace(run_id=None, ok=False, error=code)
            lease_id = str(acq["lease_id"])
            keeper = LeaseKeeper(tenant_store, lease_id, ttl=ttl, name="schedule-lease-renew").start()
    try:
        guard = _tenant_schedule_guard(rec, tenant_store)
        if guard is not None:
            return guard
        kind = str(rec.get("kind") or "flow")
        if kind == "ai":
            return fire_ai(cfg, rec, state=ai_state, client=ai_client, llm_config=ai_llm_config)
        from phonectl.service import AppState

        state = ai_state or AppState(cfg)
        flows_ref = rec.get("flows")
        flows_data: dict[str, Any] | None = None
        flows_arg = flows_ref
        if isinstance(flows_ref, str) and flows_ref.startswith("cfg:"):
            flows_arg = None
            flows_data = _load_cfg_flows(cfg, flows_ref[4:])
        return state.run_sync(rec["flow"], rec.get("device_id"), rec.get("vars"),
                              flows=flows_arg, flows_data=flows_data)
    finally:
        if keeper is not None:
            keeper.stop()
        if lease_id and tenant_store is not None:
            tenant_store.release_lease(lease_id)


def fire_ai(
    cfg: Any,
    rec: dict[str, Any],
    *,
    state: Any = None,
    client: Any = None,
    llm_config: Any = None,
    on_event: Any = None,
) -> SimpleNamespace:
    """执行一条 kind=ai 定时任务，返回 {run_id, ok, error} 兼容对象。"""
    from phonectl.ai.agent import PROMPT_TEMPLATES, run_agent
    from phonectl.service import AppState

    p = rec.get("payload") or {}
    goal = (p.get("goal") or "").strip()
    tpl = p.get("template")
    if not goal and tpl:
        goal = PROMPT_TEMPLATES.get(str(tpl), "")
    if not goal:
        return SimpleNamespace(run_id=None, ok=False, error="AI 任务缺少 goal/template")
    if client is None:
        from phonectl.ai.llm import LlmClient, LlmConfig

        client = LlmClient(llm_config or LlmConfig.from_env())
    st = state or AppState(cfg)
    try:
        st.refresh_devices()
        did = st.device_id(p.get("device_id"))
        from phonectl.ai.selectors import resolve_devices

        targets = resolve_devices(st, p.get("devices"), default_ids=[did],
                                  max_devices=int(p.get("max_devices") or 8))
        res = run_agent(
            st, targets[0], goal, client,
            max_steps=int(p.get("max_steps") or 8),
            on_event=on_event, targets=targets,
            dry_run=bool(p.get("dry_run")),
            max_devices=int(p.get("max_devices") or 8),
            max_tokens=int(p.get("max_tokens") or 0),
        )
        return SimpleNamespace(run_id=res.get("run_id"), ok=bool(res.get("ok")),
                               error=res.get("reason"), result=res)
    except Exception as exc:  # noqa: BLE001
        return SimpleNamespace(run_id=None, ok=False, error=f"{type(exc).__name__}: {exc}")
