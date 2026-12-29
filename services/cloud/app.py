"""云控多租户服务（M22）：租户/API Key 管理（管理 token）+ 租户自助 /me 与用量上报。

env:
- PHONECTL_CLOUD_ADMIN_TOKEN 管理端 token（未配置时管理端点 503 fail-closed）
- PHONECTL_CLOUD_DB 租户库路径（默认 ~/.cache/phonectl/tenants.db）
- PHONECTL_CLOUD_PORT 端口（默认 8853，仅 __main__ 用）
"""
from __future__ import annotations

import hmac
import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Request
from pydantic import BaseModel, Field

from services.cloud.tenant_store import TenantError, TenantStore


class TenantIn(BaseModel):
    name: str
    plan: str = "pro"
    max_devices: int = Field(default=5, ge=1)
    max_concurrency: int = Field(default=1, ge=1)
    max_tasks_per_day: int = Field(default=0, ge=0)
    remote_methods: list[str] | None = None


class TenantPatch(BaseModel):
    plan: str | None = None
    max_devices: int | None = Field(default=None, ge=1)
    max_concurrency: int | None = Field(default=None, ge=1)
    max_tasks_per_day: int | None = Field(default=None, ge=0)
    disabled: bool | None = None
    remote_methods: list[str] | None = None


class KeyIn(BaseModel):
    role: str = "operator"
    scopes: list[str] = Field(default_factory=list)


class UsageIn(BaseModel):
    tasks: int = Field(default=0, ge=0)
    device_seconds: float = Field(default=0.0, ge=0)


class DeviceBindIn(BaseModel):
    device_id: str


class RemoteAgentBindIn(BaseModel):
    agent_id: str


def create_app(*, admin_token: str | None = None, db_path: str | None = None,
               audit_store: Any = None) -> FastAPI:
    app = FastAPI(title="phone-ctl-cloud", version="0.1.0")
    from phonectl.metrics import install_metrics

    install_metrics(app, "cloud", "0.1.0")
    if audit_store is None:
        from services.audit.store import audit_from_env

        audit_store = audit_from_env("cloud")
    app.state.audit_store = audit_store
    adm = admin_token if admin_token is not None else os.environ.get("PHONECTL_CLOUD_ADMIN_TOKEN", "")
    db_file = db_path if db_path is not None else os.environ.get(
        "PHONECTL_CLOUD_DB", str(Path("~/.cache/phonectl/tenants.db").expanduser()))
    store = TenantStore(db_file)
    app.state.store = store
    app.state.admin_token = adm
    app.state.db_path = str(db_file)

    @app.middleware("http")
    async def _audit_mw(request: Request, call_next: Any) -> Any:
        response = await call_next(request)
        if audit_store is not None and request.method not in ("GET", "HEAD", "OPTIONS"):
            if request.headers.get("X-Cloud-Admin-Token"):
                actor_type, actor_id = "admin", "cloud-admin"
            elif request.headers.get("X-API-Key"):
                actor_type, actor_id = "tenant_key", ""
            else:
                actor_type, actor_id = "anonymous", ""
            try:
                audit_store.record(service="cloud", actor_type=actor_type, actor_id=actor_id,
                                   action=f"http.{request.method.lower()}",
                                   target_type="path", target_id=request.url.path,
                                   result=str(response.status_code),
                                   detail={"status_code": response.status_code})
            except Exception:  # noqa: BLE001
                pass
        return response


    def require_admin(supplied: str | None) -> None:
        if not adm:
            raise HTTPException(status_code=503, detail="cloud_admin_not_configured")
        if not supplied or not hmac.compare_digest(adm, supplied):
            raise HTTPException(status_code=401, detail="bad_admin_token")

    def tenant_from_key(req: Request) -> dict[str, Any]:
        key = req.headers.get("X-API-Key", "")
        info = store.verify_key(key)
        if info is None:
            raise HTTPException(status_code=401, detail="bad_api_key")
        return info

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {"ok": True, "admin_ready": bool(adm), "db": app.state.db_path,
                "db_backend": store.db.backend, "version": "0.1.0"}

    @app.get("/", include_in_schema=False)
    async def root_redirect() -> Any:
        from fastapi.responses import RedirectResponse

        return RedirectResponse(url="/admin")

    @app.get("/admin", include_in_schema=False)
    async def admin_page() -> Any:
        from fastapi.responses import HTMLResponse

        html = (Path(__file__).with_name("admin.html")).read_text(encoding="utf-8")
        return HTMLResponse(html, headers={"Cache-Control": "no-store"})

    # ---- 管理端 ----
    @app.post("/tenants")
    async def create_tenant(body: TenantIn, x_cloud_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_admin(x_cloud_admin_token)
        try:
            t = store.create_tenant(body.name, plan=body.plan, max_devices=body.max_devices,
                                    max_concurrency=body.max_concurrency, max_tasks_per_day=body.max_tasks_per_day,
                                    remote_methods=body.remote_methods)
        except TenantError as exc:
            raise HTTPException(status_code=400, detail=f"{exc.code}: {exc.message}") from exc
        return {"ok": True, "tenant": t}

    @app.get("/tenants")
    async def list_tenants(x_cloud_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_admin(x_cloud_admin_token)
        return {"ok": True, "tenants": store.list_tenants()}

    @app.get("/tenants/{tenant_id}")
    async def get_tenant(tenant_id: str, x_cloud_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_admin(x_cloud_admin_token)
        t = store.get_tenant(tenant_id)
        if t is None:
            raise HTTPException(status_code=404, detail="tenant_not_found")
        return {"ok": True, "tenant": t}

    @app.patch("/tenants/{tenant_id}")
    async def patch_tenant(tenant_id: str, body: TenantPatch,
                           x_cloud_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_admin(x_cloud_admin_token)
        kw: dict[str, Any] = {"plan": body.plan, "max_devices": body.max_devices,
                              "max_concurrency": body.max_concurrency,
                              "max_tasks_per_day": body.max_tasks_per_day, "disabled": body.disabled}
        if "remote_methods" in body.model_fields_set:
            kw["remote_methods"] = body.remote_methods
        try:
            t = store.update_tenant(tenant_id, **kw)
        except TenantError as exc:
            raise HTTPException(status_code=404 if exc.code == "not_found" else 400,
                                detail=f"{exc.code}: {exc.message}") from exc
        return {"ok": True, "tenant": t}

    @app.delete("/tenants/{tenant_id}")
    async def delete_tenant(tenant_id: str, x_cloud_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_admin(x_cloud_admin_token)
        if not store.delete_tenant(tenant_id):
            raise HTTPException(status_code=404, detail="tenant_not_found")
        return {"ok": True, "tenant_id": tenant_id}

    @app.post("/tenants/{tenant_id}/keys")
    async def create_key(tenant_id: str, body: KeyIn,
                         x_cloud_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_admin(x_cloud_admin_token)
        try:
            k = store.create_key(tenant_id, role=body.role, scopes=body.scopes)
        except TenantError as exc:
            raise HTTPException(status_code=404 if exc.code == "not_found" else 400,
                                detail=f"{exc.code}: {exc.message}") from exc
        return {"ok": True, "key": k}

    @app.get("/tenants/{tenant_id}/keys")
    async def list_keys(tenant_id: str, x_cloud_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_admin(x_cloud_admin_token)
        if store.get_tenant(tenant_id) is None:
            raise HTTPException(status_code=404, detail="tenant_not_found")
        return {"ok": True, "keys": store.list_keys(tenant_id)}

    @app.delete("/keys/{key_id}")
    async def revoke_key(key_id: str, x_cloud_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_admin(x_cloud_admin_token)
        if not store.revoke_key(key_id):
            raise HTTPException(status_code=404, detail="key_not_found_or_already_revoked")
        return {"ok": True, "key_id": key_id}

    @app.get("/tenants/{tenant_id}/usage")
    async def admin_usage(tenant_id: str, x_cloud_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_admin(x_cloud_admin_token)
        if store.get_tenant(tenant_id) is None:
            raise HTTPException(status_code=404, detail="tenant_not_found")
        t = store.get_tenant(tenant_id)
        assert t is not None
        return {"ok": True, "tenant_id": tenant_id, "usage": store.get_usage(tenant_id),
                "quota": {"max_tasks_per_day": t["max_tasks_per_day"]}}

    # ---- 租户自助（X-API-Key）----
    @app.post("/tenants/{tenant_id}/devices")
    async def bind_device(tenant_id: str, body: DeviceBindIn,
                          x_cloud_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_admin(x_cloud_admin_token)
        try:
            res = store.bind_device(tenant_id, body.device_id)
        except TenantError as exc:
            code = {"not_found": 404, "device_limit": 409}.get(exc.code, 400)
            raise HTTPException(status_code=code, detail=f"{exc.code}: {exc.message}") from exc
        return {"ok": True, "binding": res, "devices": store.list_tenant_devices(tenant_id)}

    @app.get("/tenants/{tenant_id}/devices")
    async def list_devices(tenant_id: str, x_cloud_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_admin(x_cloud_admin_token)
        if store.get_tenant(tenant_id) is None:
            raise HTTPException(status_code=404, detail="tenant_not_found")
        return {"ok": True, "tenant_id": tenant_id, "devices": store.list_tenant_devices(tenant_id)}

    @app.delete("/tenants/{tenant_id}/devices/{device_id}")
    async def unbind_device(tenant_id: str, device_id: str,
                            x_cloud_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_admin(x_cloud_admin_token)
        if not store.unbind_device(tenant_id, device_id):
            raise HTTPException(status_code=404, detail="binding_not_found")
        return {"ok": True, "tenant_id": tenant_id, "device_id": device_id}

    @app.post("/tenants/{tenant_id}/remote-agents")
    async def bind_remote_agent(tenant_id: str, body: RemoteAgentBindIn,
                                x_cloud_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_admin(x_cloud_admin_token)
        try:
            res = store.bind_remote_agent(tenant_id, body.agent_id)
        except TenantError as exc:
            raise HTTPException(status_code=404 if exc.code == "not_found" else 400,
                                detail=f"{exc.code}: {exc.message}") from exc
        return {"ok": True, "binding": res, "remote_agents": store.list_remote_agents(tenant_id)}

    @app.get("/tenants/{tenant_id}/remote-agents")
    async def list_remote_agents(tenant_id: str, x_cloud_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_admin(x_cloud_admin_token)
        if store.get_tenant(tenant_id) is None:
            raise HTTPException(status_code=404, detail="tenant_not_found")
        return {"ok": True, "tenant_id": tenant_id, "remote_agents": store.list_remote_agents(tenant_id)}

    @app.delete("/tenants/{tenant_id}/remote-agents/{agent_id}")
    async def unbind_remote_agent(tenant_id: str, agent_id: str,
                                  x_cloud_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_admin(x_cloud_admin_token)
        if not store.unbind_remote_agent(tenant_id, agent_id):
            raise HTTPException(status_code=404, detail="binding_not_found")
        return {"ok": True, "tenant_id": tenant_id, "agent_id": agent_id}

    @app.get("/me")
    async def me(request: Request) -> dict[str, Any]:
        info = tenant_from_key(request)
        return {"ok": True, "tenant": info["tenant"], "key_id": info["key_id"],
                "role": info["role"], "scopes": info["scopes"], "key_prefix": info["key_prefix"],
                "devices": store.list_tenant_devices(info["tenant"]["id"]),
                "remote_agents": store.list_remote_agents(info["tenant"]["id"])}

    @app.post("/usage/report")
    async def report_usage(request: Request, body: UsageIn) -> dict[str, Any]:
        info = tenant_from_key(request)
        tid = info["tenant"]["id"]
        if body.tasks > 0:
            allowed, q = store.check_task_allowed(tid, extra_tasks=body.tasks)
            if not allowed:
                raise HTTPException(status_code=429, detail={"code": "quota_exceeded", **q})
        usage = store.record_usage(tid, tasks=body.tasks, device_seconds=body.device_seconds)
        allowed, q = store.check_task_allowed(tid, extra_tasks=0)
        return {"ok": True, "usage": usage, "quota": q, "allowed": allowed}

    return app


def main() -> None:  # pragma: no cover
    import uvicorn

    port = int(os.environ.get("PHONECTL_CLOUD_PORT", "8853"))
    from phonectl.tls import tls_uvicorn_kwargs

    uvicorn.run(create_app(), host=os.environ.get("PHONECTL_CLOUD_HOST", "127.0.0.1"), port=port,
                **tls_uvicorn_kwargs())


if __name__ == "__main__":  # pragma: no cover
    main()
