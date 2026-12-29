"""脚本市场最小闭环服务（M23）：上传 → 审核 → 下载/新版本（SQLite）。

env:
- PHONECTL_MARKET_ADMIN_TOKEN 管理端 token（未配置时管理端点 503 fail-closed）
- PHONECTL_MARKET_DB 默认 ~/.cache/phonectl/market.db
- PHONECTL_MARKET_HOST / PHONECTL_MARKET_PORT（默认 127.0.0.1:8856）
"""
from __future__ import annotations

import hmac
import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from services.market.store import MarketError, MarketStore


class ListingIn(BaseModel):
    name: str
    content: str
    description: str = ""
    category: str = "script"
    version: str = "1.0.0"
    filename: str = "main.js"
    lang: str = "javascript"
    price_cents: int = Field(default=0, ge=0)
    author: str = ""


class VersionIn(BaseModel):
    version: str
    content: str
    filename: str | None = None
    changelog: str = ""


class ReviewIn(BaseModel):
    action: str
    reason: str = ""
    reviewer: str = "admin"


class CanaryIn(BaseModel):
    version: str
    content: str
    filename: str | None = None
    percent: int = 10
    changelog: str = ""


class PercentIn(BaseModel):
    percent: int


class RollbackIn(BaseModel):
    version: str | None = None


def _status_code(code: str) -> int:
    return {"not_found": 404, "not_pending": 409, "duplicate_version": 409, "content_too_large": 413,
            "not_approved": 403, "no_canary": 404, "canary_not_approved": 409,
            "no_previous_version": 409}.get(code, 400)


def create_app(*, admin_token: str | None = None, db_path: str | None = None,
               audit_store: Any = None) -> FastAPI:
    app = FastAPI(title="phone-ctl-market", version="0.1.0")
    from phonectl.metrics import install_metrics

    install_metrics(app, "market", "0.1.0")
    if audit_store is None:
        from services.audit.store import audit_from_env

        audit_store = audit_from_env("market")
    app.state.audit_store = audit_store
    adm = admin_token if admin_token is not None else os.environ.get("PHONECTL_MARKET_ADMIN_TOKEN", "")
    db_file = db_path if db_path is not None else os.environ.get(
        "PHONECTL_MARKET_DB", str(Path("~/.cache/phonectl/market.db").expanduser()))
    store = MarketStore(db_file)
    app.state.store = store
    app.state.admin_token = adm
    app.state.db_path = str(db_file)

    @app.middleware("http")
    async def _audit_mw(request: Request, call_next: Any) -> Any:
        response = await call_next(request)
        if audit_store is not None and request.method not in ("GET", "HEAD", "OPTIONS"):
            if request.headers.get("X-Market-Admin-Token"):
                actor_type, actor_id = "admin", "market-admin"
            else:
                actor_type, actor_id = "anonymous", ""
            try:
                audit_store.record(service="market", actor_type=actor_type, actor_id=actor_id,
                                   action=f"http.{request.method.lower()}",
                                   target_type="path", target_id=request.url.path,
                                   result=str(response.status_code),
                                   detail={"status_code": response.status_code})
            except Exception:  # noqa: BLE001
                pass
        return response

    def require_admin(supplied: str | None) -> None:
        if not adm:
            raise HTTPException(status_code=503, detail="market_admin_not_configured")
        if not supplied or not hmac.compare_digest(adm, supplied):
            raise HTTPException(status_code=401, detail="bad_admin_token")

    def err(exc: MarketError) -> HTTPException:
        return HTTPException(status_code=_status_code(exc.code), detail=f"{exc.code}: {exc.message}")

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {"ok": True, "admin_ready": bool(adm), "db": app.state.db_path,
                "db_backend": store.db.backend, "version": "0.1.0"}

    # ---- 管理端 ----
    @app.post("/listings")
    async def create_listing(body: ListingIn, x_market_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_admin(x_market_admin_token)
        try:
            item = store.create_listing(body.name, body.content, description=body.description,
                                        category=body.category, version=body.version, filename=body.filename,
                                        lang=body.lang, price_cents=body.price_cents, author=body.author)
        except MarketError as exc:
            raise err(exc) from exc
        return {"ok": True, "listing": item}

    @app.get("/listings")
    async def admin_list(status: str | None = None, q: str | None = None, category: str | None = None,
                         limit: int = Query(default=50, ge=1, le=200), offset: int = Query(default=0, ge=0),
                         x_market_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_admin(x_market_admin_token)
        try:
            res = store.list_listings(status=status, q=q, category=category, limit=limit, offset=offset)
        except MarketError as exc:
            raise err(exc) from exc
        return {"ok": True, **res, "stats": store.stats()}

    @app.get("/listings/{listing_id}")
    async def admin_get(listing_id: str, include_versions: bool = True,
                        x_market_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_admin(x_market_admin_token)
        item = store.get_listing(listing_id, include_content=True, include_versions=include_versions)
        if item is None:
            raise HTTPException(status_code=404, detail="not_found")
        return {"ok": True, "listing": item}

    @app.post("/listings/{listing_id}/versions")
    async def add_version(listing_id: str, body: VersionIn,
                          x_market_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_admin(x_market_admin_token)
        try:
            item = store.add_version(listing_id, body.content, body.version, filename=body.filename,
                                     changelog=body.changelog)
        except MarketError as exc:
            raise err(exc) from exc
        return {"ok": True, "listing": item}

    @app.post("/listings/{listing_id}/review")
    async def review(listing_id: str, body: ReviewIn,
                     x_market_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_admin(x_market_admin_token)
        try:
            item = store.review(listing_id, body.action, reason=body.reason, reviewer=body.reviewer)
        except MarketError as exc:
            raise err(exc) from exc
        return {"ok": True, "listing": item}

    @app.delete("/listings/{listing_id}")
    async def delete_listing(listing_id: str, x_market_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_admin(x_market_admin_token)
        if not store.delete_listing(listing_id):
            raise HTTPException(status_code=404, detail="not_found")
        return {"ok": True, "listing_id": listing_id}

    # ---- 灰度（canary）与回滚（管理端）----
    @app.post("/listings/{listing_id}/canary")
    async def set_canary(listing_id: str, body: CanaryIn,
                         x_market_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_admin(x_market_admin_token)
        try:
            item = store.set_canary(listing_id, body.content, body.version, filename=body.filename,
                                    percent=body.percent, changelog=body.changelog)
        except MarketError as exc:
            raise err(exc) from exc
        return {"ok": True, "listing": item}

    @app.post("/listings/{listing_id}/canary/review")
    async def review_canary(listing_id: str, body: ReviewIn,
                            x_market_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_admin(x_market_admin_token)
        try:
            item = store.review_canary(listing_id, body.action, reason=body.reason, reviewer=body.reviewer)
        except MarketError as exc:
            raise err(exc) from exc
        return {"ok": True, "listing": item}

    @app.post("/listings/{listing_id}/canary/percent")
    async def set_canary_percent(listing_id: str, body: PercentIn,
                                 x_market_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_admin(x_market_admin_token)
        try:
            item = store.set_canary_percent(listing_id, body.percent)
        except MarketError as exc:
            raise err(exc) from exc
        return {"ok": True, "listing": item}

    @app.post("/listings/{listing_id}/canary/promote")
    async def promote_canary(listing_id: str,
                             x_market_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_admin(x_market_admin_token)
        try:
            item = store.promote_canary(listing_id)
        except MarketError as exc:
            raise err(exc) from exc
        return {"ok": True, "listing": item}

    @app.post("/listings/{listing_id}/canary/abort")
    async def abort_canary(listing_id: str,
                           x_market_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_admin(x_market_admin_token)
        try:
            item = store.abort_canary(listing_id)
        except MarketError as exc:
            raise err(exc) from exc
        return {"ok": True, "listing": item}

    @app.post("/listings/{listing_id}/rollback")
    async def rollback_listing(listing_id: str, body: RollbackIn | None = None,
                               x_market_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_admin(x_market_admin_token)
        try:
            item = store.rollback_listing(listing_id, body.version if body else None)
        except MarketError as exc:
            raise err(exc) from exc
        return {"ok": True, "listing": item}

    # ---- 公开市场（仅 approved）----
    @app.get("/market/listings")
    async def public_list(q: str | None = None, category: str | None = None,
                          limit: int = Query(default=50, ge=1, le=200), offset: int = Query(default=0, ge=0)) -> dict[str, Any]:
        try:
            res = store.list_listings(status="approved", q=q, category=category, limit=limit, offset=offset)
        except MarketError as exc:
            raise err(exc) from exc
        return {"ok": True, **res}

    @app.get("/market/listings/{listing_id}")
    async def public_detail(listing_id: str) -> dict[str, Any]:
        item = store.get_listing(listing_id, include_content=False, include_versions=True)
        if item is None or item["status"] != "approved":
            raise HTTPException(status_code=404, detail="not_found")
        return {"ok": True, "listing": item}

    @app.get("/market/listings/{listing_id}/download")
    async def public_download(listing_id: str, actor: str = "") -> PlainTextResponse:
        try:
            item = store.download(listing_id, actor=actor)
        except MarketError as exc:
            raise err(exc) from exc
        return PlainTextResponse(item["content"], media_type="text/plain; charset=utf-8", headers={
            "X-Script-Sha256": item["sha256"], "X-Listing-Version": item["version"],
            "X-Listing-Channel": item.get("channel", "stable"),
            "Content-Disposition": f'attachment; filename="{item["filename"]}"'})

    return app


def main() -> None:  # pragma: no cover
    import uvicorn

    port = int(os.environ.get("PHONECTL_MARKET_PORT", "8856"))
    from phonectl.tls import tls_uvicorn_kwargs

    uvicorn.run(create_app(), host=os.environ.get("PHONECTL_MARKET_HOST", "127.0.0.1"), port=port,
                **tls_uvicorn_kwargs())


if __name__ == "__main__":  # pragma: no cover
    main()
