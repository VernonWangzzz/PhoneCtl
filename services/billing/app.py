"""计费/卡密服务（M22）：套餐、卡密生成/兑换、订单、账本。

env:
- PHONECTL_BILLING_ADMIN_TOKEN 管理端 token（未配置管理端点 503 fail-closed）
- PHONECTL_BILLING_DB 计费库（默认 ~/.cache/phonectl/billing.db）
- PHONECTL_TENANT_DB / PHONECTL_CLOUD_DB 租户库（默认 ~/.cache/phonectl/tenants.db）
- PHONECTL_BILLING_PORT 端口（默认 8854）
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Request
from pydantic import BaseModel, Field

from services.billing.store import BillingError, BillingStore
from services.cloud.tenant_store import TenantStore


class PlanIn(BaseModel):
    id: str
    name: str = ""
    price_cents: int = Field(default=0, ge=0)
    days: int = Field(default=30, ge=1)
    max_devices: int = Field(default=1, ge=1)
    max_concurrency: int = Field(default=1, ge=1)
    max_tasks_per_day: int = Field(default=0, ge=0)
    remote_methods: list[str] | None = None
    description: str = ""
    active: bool = True


class CardsGenIn(BaseModel):
    plan_id: str
    count: int = Field(default=1, ge=1, le=1000)
    days: int | None = Field(default=None, ge=1)
    batch: str | None = None
    expires_at: float | None = None
    note: str | None = None


class OrderIn(BaseModel):
    tenant_id: str
    plan_id: str
    amount_cents: int | None = Field(default=None, ge=0)
    note: str | None = None


class PayIn(BaseModel):
    external_ref: str | None = None


class RedeemIn(BaseModel):
    code: str


class RefundIn(BaseModel):
    reason: str | None = None


def create_app(*, admin_token: str | None = None, billing_db: str | None = None,
               tenant_store: TenantStore | None = None, webhook_secret: str | None = None,
               audit_store: Any = None) -> FastAPI:
    app = FastAPI(title="phone-ctl-billing", version="0.2.0")
    from phonectl.metrics import install_metrics

    install_metrics(app, "billing", "0.2.0")
    if audit_store is None:
        from services.audit.store import audit_from_env

        audit_store = audit_from_env("billing")
    app.state.audit_store = audit_store
    adm = admin_token if admin_token is not None else os.environ.get("PHONECTL_BILLING_ADMIN_TOKEN", "")
    wh_secret = webhook_secret if webhook_secret is not None else os.environ.get("PHONECTL_BILLING_WEBHOOK_SECRET", "")
    bdb = billing_db if billing_db is not None else os.environ.get(
        "PHONECTL_BILLING_DB", str(Path("~/.cache/phonectl/billing.db").expanduser()))
    if tenant_store is None:
        tdb = (os.environ.get("PHONECTL_TENANT_DB") or os.environ.get("PHONECTL_CLOUD_DB")
               or str(Path("~/.cache/phonectl/tenants.db").expanduser()))
        tenant_store = TenantStore(tdb)
    store = BillingStore(bdb)
    app.state.store = store
    app.state.tenants = tenant_store
    app.state.admin_token = adm
    app.state.webhook_secret = wh_secret

    @app.middleware("http")
    async def _audit_mw(request: Request, call_next: Any) -> Any:
        response = await call_next(request)
        if audit_store is not None and request.method not in ("GET", "HEAD", "OPTIONS"):
            path = request.url.path
            if request.headers.get("X-Billing-Admin-Token"):
                actor_type, actor_id = "admin", "billing-admin"
            elif path == "/payments/webhook":
                actor_type, actor_id = "webhook", "billing-webhook"
            elif request.headers.get("X-API-Key"):
                actor_type, actor_id = "tenant_key", ""
            else:
                actor_type, actor_id = "anonymous", ""
            try:
                audit_store.record(service="billing", actor_type=actor_type, actor_id=actor_id,
                                   action=f"http.{request.method.lower()}", target_type="path",
                                   target_id=path, result=str(response.status_code),
                                   detail={"status_code": response.status_code})
            except Exception:  # noqa: BLE001
                pass
        return response


    def require_admin(supplied: str | None) -> None:
        if not adm:
            raise HTTPException(status_code=503, detail="billing_admin_not_configured")
        if not supplied or not hmac.compare_digest(adm, supplied):
            raise HTTPException(status_code=401, detail="bad_admin_token")

    def tenant_auth(request: Request) -> dict[str, Any]:
        key = request.headers.get("X-API-Key") or request.query_params.get("api_key") or ""
        info = tenant_store.verify_key(key) if tenant_store is not None else None
        if info is None:
            raise HTTPException(status_code=401, detail="bad_api_key")
        return info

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
        return {"ok": True, "admin_ready": bool(adm), "webhook_ready": bool(wh_secret),
                "billing_db": bdb, "db_backend": store.db.backend, "version": "0.2.0"}

    # ---- 管理端 ----
    @app.get("/plans")
    async def list_plans(active_only: bool = False) -> dict[str, Any]:
        return {"ok": True, "plans": store.list_plans(active_only=active_only)}

    @app.post("/plans")
    async def upsert_plan(body: PlanIn, x_billing_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_admin(x_billing_admin_token)
        try:
            p = store.upsert_plan(body.model_dump())
        except BillingError as exc:
            raise HTTPException(status_code=400, detail=f"{exc.code}: {exc.message}") from exc
        return {"ok": True, "plan": p}

    @app.post("/cards/generate")
    async def generate_cards(body: CardsGenIn, x_billing_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_admin(x_billing_admin_token)
        try:
            out = store.generate_cards(body.plan_id, body.count, days=body.days, batch=body.batch,
                                       expires_at=body.expires_at, note=body.note)
        except BillingError as exc:
            code = 404 if exc.code == "plan_not_found" else 400
            raise HTTPException(status_code=code, detail=f"{exc.code}: {exc.message}") from exc
        out["note"] = "卡密明文仅本次返回，库中只存哈希"
        return out

    @app.get("/cards")
    async def list_cards(batch: str | None = None, redeemed: bool | None = None,
                         x_billing_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_admin(x_billing_admin_token)
        return {"ok": True, "cards": store.list_cards(batch=batch, redeemed=redeemed)}

    @app.post("/orders")
    async def create_order(body: OrderIn, x_billing_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_admin(x_billing_admin_token)
        if tenant_store is not None and tenant_store.get_tenant(body.tenant_id) is None:
            raise HTTPException(status_code=404, detail="tenant_not_found")
        try:
            o = store.create_order(body.tenant_id, body.plan_id, amount_cents=body.amount_cents, note=body.note)
        except BillingError as exc:
            code = 404 if exc.code == "plan_not_found" else 400
            raise HTTPException(status_code=code, detail=f"{exc.code}: {exc.message}") from exc
        return {"ok": True, "order": o}

    @app.post("/orders/{order_id}/pay")
    async def pay_order(order_id: str, body: PayIn, x_billing_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_admin(x_billing_admin_token)
        res = store.pay_order(order_id, tenant_store, external_ref=body.external_ref)
        if not res.get("ok"):
            code = 404 if res.get("code") == "order_not_found" else 400
            raise HTTPException(status_code=code, detail=res)
        return res

    @app.post("/orders/{order_id}/cancel")
    async def cancel_order(order_id: str, x_billing_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_admin(x_billing_admin_token)
        res = store.cancel_order(order_id)
        if not res.get("ok"):
            raise HTTPException(status_code=404 if res.get("code") == "order_not_found" else 400, detail=res)
        return res

    @app.post("/orders/{order_id}/refund")
    async def refund_order(order_id: str, body: RefundIn,
                           x_billing_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_admin(x_billing_admin_token)
        res = store.refund_order(order_id, tenant_store, reason=body.reason)
        if not res.get("ok"):
            raise HTTPException(status_code=404 if res.get("code") == "order_not_found" else 400, detail=res)
        return res

    @app.post("/payments/webhook")
    async def payments_webhook(request: Request) -> dict[str, Any]:
        """支付回调：时间戳 + HMAC。头 X-Billing-Timestamp(unix 秒) 与 X-Billing-Signature=hex(HMAC_SHA256(secret, f"{ts}.{raw_body}"))。"""
        if not wh_secret:
            raise HTTPException(status_code=503, detail="webhook_not_configured")
        raw = await request.body()
        ts_raw = request.headers.get("X-Billing-Timestamp", "").strip()
        try:
            ts_val = float(ts_raw)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=400, detail="bad_timestamp") from exc
        tol = float(os.environ.get("PHONECTL_BILLING_WEBHOOK_TOLERANCE", "300"))
        now_ts = datetime.now(timezone.utc).timestamp()
        if abs(now_ts - ts_val) > tol:
            raise HTTPException(status_code=400, detail="timestamp_expired")
        sig = request.headers.get("X-Billing-Signature", "")
        expected = hmac.new(wh_secret.encode("utf-8"), (ts_raw + ".").encode("utf-8") + raw, hashlib.sha256).hexdigest()
        if not sig or not hmac.compare_digest(expected, sig.strip().lower()):
            raise HTTPException(status_code=401, detail="bad_signature")
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=400, detail="bad_payload") from exc
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="bad_payload")
        oid = str(payload.get("order_id") or "").strip()
        st = str(payload.get("status") or "").strip().lower()
        if not oid or st not in ("paid", "failed"):
            raise HTTPException(status_code=400, detail="need order_id and status=paid|failed")
        event_id = str(payload.get("event_id") or "").strip()
        if event_id:
            existing = store.get_webhook_event(event_id)
            if existing is not None:
                return {"ok": True, "kind": "duplicate_event", "event": existing}
        if st == "failed":
            res = store.fail_order(oid, reason=payload.get("reason"))
            if not res.get("ok"):
                raise HTTPException(status_code=404 if res.get("code") == "order_not_found" else 400, detail=res)
        else:
            o = store.get_order(oid)
            if o is None:
                raise HTTPException(status_code=404, detail={"ok": False, "code": "order_not_found"})
            if payload.get("amount_cents") is not None and int(payload["amount_cents"]) != int(o["amount_cents"]):
                raise HTTPException(status_code=400, detail={"ok": False, "code": "amount_mismatch"})
            res = store.pay_order(oid, tenant_store, external_ref=payload.get("external_ref"))
            if not res.get("ok"):
                raise HTTPException(status_code=400, detail=res)
        eid = event_id or ("evt_" + secrets.token_hex(6))
        store.record_webhook_event(eid, oid, st, payload)
        res["event_id"] = eid
        return res

    @app.get("/webhook/events")
    async def webhook_events(limit: int = 100, x_billing_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_admin(x_billing_admin_token)
        return {"ok": True, "events": store.list_webhook_events(limit)}

    @app.get("/orders")
    async def list_orders(tenant_id: str | None = None, x_billing_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_admin(x_billing_admin_token)
        return {"ok": True, "orders": store.list_orders(tenant_id)}

    @app.get("/ledger")
    async def list_ledger(tenant_id: str | None = None, limit: int = 100,
                          x_billing_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_admin(x_billing_admin_token)
        return {"ok": True, "ledger": store.list_ledger(tenant_id, limit)}

    # ---- 租户自助（X-API-Key）----
    @app.post("/redeem")
    async def redeem(request: Request, body: RedeemIn) -> dict[str, Any]:
        info = tenant_auth(request)
        res = store.redeem_card(body.code, info["tenant"]["id"], tenant_store)
        if not res.get("ok"):
            code = res.get("code")
            status = {"card_not_found": 404}.get(str(code), 400)
            raise HTTPException(status_code=status, detail=res)
        return res

    @app.get("/me/billing")
    async def me_billing(request: Request) -> dict[str, Any]:
        info = tenant_auth(request)
        tid = info["tenant"]["id"]
        return {"ok": True, "tenant": tenant_store.get_tenant(tid) if tenant_store else None,
                "orders": store.list_orders(tid), "ledger": store.list_ledger(tid)}

    return app


def main() -> None:  # pragma: no cover
    import uvicorn

    port = int(os.environ.get("PHONECTL_BILLING_PORT", "8854"))
    from phonectl.tls import tls_uvicorn_kwargs

    uvicorn.run(create_app(), host=os.environ.get("PHONECTL_BILLING_HOST", "127.0.0.1"), port=port,
                **tls_uvicorn_kwargs())


if __name__ == "__main__":  # pragma: no cover
    main()
