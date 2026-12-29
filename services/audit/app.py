"""审计日志服务（M22）：写入/查询跨服务审计事件。

env:
- PHONECTL_AUDIT_DB 审计库路径（默认 ~/.cache/phonectl/audit.db）
- PHONECTL_AUDIT_ADMIN_TOKEN 管理 token（未配置端点 503 fail-closed）
- PHONECTL_AUDIT_PORT 端口（默认 8855）
- PHONECTL_AUDIT_ALERT_RULES 告警规则 JSON 数组或文件路径（可选；配置后在 POST /events 写入后同步评估，非法规则启动即报错）
- PHONECTL_AUDIT_ALERT_WEBHOOK 告警触发后 POST 的 URL（可选；失败不影响事件写入，结果在 CLI delivery 中回报）
"""
from __future__ import annotations

import hmac
import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from services.audit.store import AuditStore


class EventIn(BaseModel):
    service: str
    actor_type: str = ""
    actor_id: str = ""
    action: str
    target_type: str = ""
    target_id: str = ""
    result: str = "ok"
    detail: dict[str, Any] = Field(default_factory=dict)


def create_app(*, admin_token: str | None = None, db_path: str | None = None,
               alert_rules: str | list[dict[str, Any]] | None = None,
               alert_webhook: str | None = None) -> FastAPI:
    app = FastAPI(title="phone-ctl-audit", version="0.1.0")
    from phonectl.metrics import install_metrics

    install_metrics(app, "audit", "0.1.0")
    adm = admin_token if admin_token is not None else os.environ.get("PHONECTL_AUDIT_ADMIN_TOKEN", "")
    db = db_path if db_path is not None else os.environ.get(
        "PHONECTL_AUDIT_DB", str(Path("~/.cache/phonectl/audit.db").expanduser()))
    store = AuditStore(db)
    app.state.store = store
    app.state.admin_token = adm
    # 告警规则：传入 str(JSON/文件路径) 或 list；None 时读取 PHONECTL_AUDIT_ALERT_RULES（非法规则直接抛错，部署期暴露配置问题）
    rules_src: Any = alert_rules
    if rules_src is None:
        rules_src = os.environ.get("PHONECTL_AUDIT_ALERT_RULES", "")
    if isinstance(rules_src, list):
        from services.audit.alerts import validate_rules

        rules = validate_rules(rules_src)
    else:
        from services.audit.alerts import load_rules

        rules = load_rules(str(rules_src)) if str(rules_src).strip() else []
    webhook = alert_webhook if alert_webhook is not None else os.environ.get("PHONECTL_AUDIT_ALERT_WEBHOOK", "")
    app.state.rules = rules
    app.state.alert_webhook = webhook or ""

    def require_admin(supplied: str | None) -> None:
        if not adm:
            raise HTTPException(status_code=503, detail="audit_admin_not_configured")
        if not supplied or not hmac.compare_digest(adm, supplied):
            raise HTTPException(status_code=401, detail="bad_admin_token")

    @app.get("/", include_in_schema=False)
    async def root_redirect() -> Any:
        from fastapi.responses import RedirectResponse

        return RedirectResponse(url="/admin")

    @app.get("/admin", include_in_schema=False)
    async def admin_page() -> Any:
        from fastapi.responses import HTMLResponse

        html = (Path(__file__).with_name("admin.html")).read_text(encoding="utf-8")
        return HTMLResponse(html, headers={"Cache-Control": "no-store"})

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {"ok": True, "admin_ready": bool(adm), "db": db, "db_backend": store.db.backend,
                "version": "0.1.0",
                "alerts_enabled": bool(app.state.rules), "alert_rules": len(app.state.rules),
                "alert_webhook_configured": bool(app.state.alert_webhook)}

    @app.post("/events")
    async def add_event(body: EventIn, x_audit_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_admin(x_audit_admin_token)
        rec = store.record(service=body.service, actor_type=body.actor_type, actor_id=body.actor_id,
                           action=body.action, target_type=body.target_type, target_id=body.target_id,
                           result=body.result, detail=body.detail)
        fired: list[str] = []
        if app.state.rules:
            try:
                from services.audit.alerts import check_and_notify

                ar = check_and_notify(store, app.state.rules, webhook_url=app.state.alert_webhook or None)
                fired = [t["rule"] for t in ar["triggers"]]
            except Exception:  # noqa: BLE001 - 告警失败不阻断事件写入
                fired = []
        out: dict[str, Any] = {"ok": True, "event": rec}
        if fired:
            out["alerts"] = fired
        return out

    @app.get("/events")
    async def list_events(service: str | None = None, actor_type: str | None = None,
                          actor_id: str | None = None, action: str | None = None,
                          target_id: str | None = None, result: str | None = None,
                          since: float | None = None, until: float | None = None,
                          limit: int = 100, offset: int = 0,
                          x_audit_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_admin(x_audit_admin_token)
        events = store.query(service=service, actor_type=actor_type, actor_id=actor_id,
                             action=action, target_id=target_id, result=result,
                             since=since, until=until, limit=limit, offset=offset)
        total = store.count(service=service, actor_type=actor_type, actor_id=actor_id,
                            action=action, target_id=target_id, result=result)
        return {"ok": True, "total": total, "events": events}

    return app


def main() -> None:  # pragma: no cover
    import uvicorn

    port = int(os.environ.get("PHONECTL_AUDIT_PORT", "8855"))
    from phonectl.tls import tls_uvicorn_kwargs

    uvicorn.run(create_app(), host=os.environ.get("PHONECTL_AUDIT_HOST", "127.0.0.1"), port=port,
                **tls_uvicorn_kwargs())


if __name__ == "__main__":  # pragma: no cover
    main()
