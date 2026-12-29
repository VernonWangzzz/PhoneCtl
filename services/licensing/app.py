"""License HTTP 服务（M22）：/health、/verify；可选 /issue（仅当配置私钥，用于内部签发/测试）。

环境变量：
- PHONECTL_LICENSE_PUBLIC_KEY   PEM 字符串或 PEM 文件路径（/verify 必填）
- PHONECTL_LICENSE_PRIVATE_KEY  PEM 字符串或文件路径（/issue 可选）
- PHONECTL_LICENSE_PORT（默认 8852，`python -m services.licensing.app`）
"""
from __future__ import annotations

import hashlib
import hmac as _hmac
import os
import time as _time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from services.licensing.license import (
    LicenseError,
    decode_license,
    issue_license,
    license_expires_soon,
    verify_license,
)
from services.licensing.script_store import ScriptError, ScriptStore
from services.licensing.store import LicenseStore


def _read_pem(value: str | None) -> str:
    v = (value or "").strip()
    if not v:
        return ""
    if "BEGIN " in v:
        return v.replace("\\n", "\n")
    p = Path(v).expanduser()
    if p.is_file():
        return p.read_text(encoding="utf-8")
    return ""


class VerifyIn(BaseModel):
    token: str
    device_code: str | None = None


class IssueIn(BaseModel):
    device_code: str
    plan: str = "pro"
    features: list[str] = Field(default_factory=list)
    days: int | None = 30
    expires_at: str | None = None
    max_concurrency: int = 1
    max_devices: int = 1
    jti: str | None = None


class RenewIn(BaseModel):
    days: int | None = None
    expires_at: str | None = None
    plan: str | None = None
    features: list[str] | None = None
    max_devices: int | None = None
    max_concurrency: int | None = None


class RevokeIn(BaseModel):
    reason: str = ""


class ActivateIn(BaseModel):
    token: str
    fingerprint: str
    device_code: str | None = None


class HeartbeatIn(BaseModel):
    token: str
    fingerprint: str
    device_code: str | None = None


class DeactivateIn(BaseModel):
    token: str | None = None
    jti: str | None = None
    fingerprint: str | None = None
    device_code: str | None = None


class ScriptKeyIn(BaseModel):
    script_id: str
    plan: str = "basic"
    days: int | None = 30
    expires_at: str | None = None
    max_devices: int = 1
    key: str | None = None


class ScriptRevokeIn(BaseModel):
    reason: str = ""


class ScriptBlacklistIn(BaseModel):
    fingerprint: str
    reason: str = ""


class ScriptVerifyIn(BaseModel):
    script_id: str
    license_key: str
    fingerprint: str
    nonce: str
    timestamp: int | float | None = None
    signature: str | None = None


class ScriptHeartbeatIn(BaseModel):
    session_token: str


class ScriptLogoutIn(BaseModel):
    session_token: str


def create_app(*, public_key: str | None = None, private_key: str | None = None,
               db_path: str | None = None, lease_ttl: float | None = None,
               admin_token: str | None = None, script_hmac_secret: str | None = None,
               script_ttl: float | None = None) -> FastAPI:
    app = FastAPI(title="phone-ctl-licensing", version="0.3.0")
    from phonectl.metrics import install_metrics

    install_metrics(app, "licensing", "0.3.0")
    pub_pem = _read_pem(public_key if public_key is not None else os.environ.get("PHONECTL_LICENSE_PUBLIC_KEY"))
    priv_pem = _read_pem(private_key if private_key is not None else os.environ.get("PHONECTL_LICENSE_PRIVATE_KEY"))
    db_file = db_path if db_path is not None else os.environ.get(
        "PHONECTL_LICENSE_DB", str(Path("~/.cache/phonectl/licensing.db").expanduser()))
    ttl = float(lease_ttl if lease_ttl is not None else os.environ.get("PHONECTL_LICENSE_LEASE_TTL", "120"))
    adm = admin_token if admin_token is not None else os.environ.get("PHONECTL_LICENSE_ADMIN_TOKEN", "")
    s_secret = script_hmac_secret if script_hmac_secret is not None else os.environ.get("PHONECTL_SCRIPT_HMAC_SECRET", "")
    s_ttl = float(script_ttl if script_ttl is not None else os.environ.get("PHONECTL_SCRIPT_SESSION_TTL", "300"))
    app.state.public_key = pub_pem
    app.state.private_key = priv_pem
    app.state.lease_ttl = ttl
    app.state.store = LicenseStore(db_file) if (pub_pem or priv_pem) else None
    app.state.script_store = ScriptStore(db_file) if (pub_pem or priv_pem) else None
    app.state.script_hmac_secret = s_secret
    app.state.script_ttl = s_ttl

    @app.get("/health")
    async def health() -> dict[str, Any]:
        _st = app.state.store or app.state.script_store
        return {"ok": True, "verify_ready": bool(pub_pem), "issue_ready": bool(priv_pem),
                "db_backend": _st.db.backend if _st is not None else "sqlite",
                "activate_ready": bool(pub_pem), "store_ready": bool(app.state.store),
                "script_ready": bool(app.state.script_store), "script_hmac": bool(s_secret),
                "script_admin_ready": bool(adm), "script_session_ttl_s": s_ttl,
                "alg": "Ed25519", "lease_ttl_s": ttl}

    @app.get("/", include_in_schema=False)
    async def root_redirect() -> Any:
        from fastapi.responses import RedirectResponse

        return RedirectResponse(url="/admin")

    @app.get("/admin", include_in_schema=False)
    async def admin_page() -> Any:
        from fastapi.responses import HTMLResponse

        html = (Path(__file__).with_name("admin.html")).read_text(encoding="utf-8")
        return HTMLResponse(html, headers={"Cache-Control": "no-store"})

    def _verify_token(token: str, device_code: str | None) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        if not pub_pem:
            return None, {"ok": False, "code": "not_configured", "message": "未配置 PHONECTL_LICENSE_PUBLIC_KEY"}
        try:
            payload = verify_license(token, pub_pem, device_code=device_code)
        except LicenseError as exc:
            return None, {"ok": False, "valid": False, "code": exc.code, "message": exc.message}
        if app.state.store is not None and app.state.store.is_revoked(str(payload.get("jti") or "")):
            return None, {"ok": False, "valid": False, "code": "revoked", "message": "license 已被吊销"}
        return payload, None

    @app.post("/activate")
    async def activate(body: ActivateIn) -> dict[str, Any]:
        payload, err = _verify_token(body.token, body.device_code)
        if err:
            return err
        assert payload is not None and app.state.store is not None
        res = app.state.store.activate(
            jti=str(payload["jti"]), device_code=str(payload["device_code"]),
            fingerprint=body.fingerprint, max_devices=int(payload.get("max_devices") or 1),
            max_concurrency=int(payload.get("max_concurrency") or 1), lease_ttl=ttl)
        res["payload"] = payload
        return res

    @app.post("/heartbeat")
    async def heartbeat(body: HeartbeatIn) -> dict[str, Any]:
        payload, err = _verify_token(body.token, body.device_code)
        if err:
            return err
        assert payload is not None and app.state.store is not None
        res = app.state.store.heartbeat(
            jti=str(payload["jti"]), device_code=str(payload["device_code"]),
            fingerprint=body.fingerprint, max_concurrency=int(payload.get("max_concurrency") or 1),
            lease_ttl=ttl)
        if res.get("ok"):
            res["payload"] = payload
            res["expires_soon"] = license_expires_soon(payload, days=7)
        return res

    @app.post("/deactivate")
    async def deactivate(body: DeactivateIn) -> dict[str, Any]:
        if app.state.store is None:
            return {"ok": False, "code": "not_configured", "message": "未配置公钥/存储"}
        jti = body.jti
        device_code = body.device_code
        if body.token:
            payload, err = _verify_token(body.token, body.device_code)
            if err:
                return err
            assert payload is not None
            jti = str(payload["jti"])
            device_code = str(payload["device_code"])
        if not jti:
            return {"ok": False, "code": "bad_request", "message": "需要 token 或 jti"}
        changed = app.state.store.deactivate(jti=jti, device_code=device_code or "",
                                             fingerprint=body.fingerprint or "")
        return {"ok": True, "changed": changed, "jti": jti}

    @app.get("/activations/{jti}")
    async def activations(jti: str) -> dict[str, Any]:
        if app.state.store is None:
            return {"ok": False, "code": "not_configured", "message": "未配置公钥/存储"}
        return {"ok": True, "jti": jti, "activations": app.state.store.list_active(jti)}

    @app.post("/verify")
    async def verify(body: VerifyIn) -> dict[str, Any]:
        if not pub_pem:
            raise HTTPException(status_code=503, detail="未配置 PHONECTL_LICENSE_PUBLIC_KEY")
        try:
            payload = verify_license(body.token, pub_pem, device_code=body.device_code)
        except LicenseError as exc:
            return {"ok": False, "valid": False, "code": exc.code, "message": exc.message}
        if app.state.store is not None and app.state.store.is_revoked(str(payload.get("jti") or "")):
            return {"ok": False, "valid": False, "code": "revoked", "message": "license 已被吊销"}
        return {"ok": True, "valid": True, "payload": payload}

    @app.post("/issue")
    async def issue(body: IssueIn) -> dict[str, Any]:
        if not priv_pem:
            raise HTTPException(status_code=503, detail="未配置 PHONECTL_LICENSE_PRIVATE_KEY（签发仅在内部/测试启用）")
        try:
            token = issue_license(
                priv_pem, device_code=body.device_code, plan=body.plan, features=body.features,
                days=body.days, expires_at=body.expires_at,
                max_concurrency=body.max_concurrency, max_devices=body.max_devices, jti=body.jti)
        except LicenseError as exc:
            raise HTTPException(status_code=400, detail={"code": exc.code, "message": exc.message}) from exc
        payload = decode_license(token)
        if app.state.store is not None:
            app.state.store.record_license(payload, action="issue")
        return {"ok": True, "token": token, "jti": payload.get("jti"),
                "expires_at": payload.get("expires_at")}

    # ---------- 许可证登记 / 列表 / 续期 / 吊销 ----------

    @app.get("/licenses")
    async def list_licenses(device_code: str | None = None, status: str | None = None,
                            q: str | None = None, limit: int = 50, offset: int = 0) -> dict[str, Any]:
        if app.state.store is None:
            return {"ok": False, "code": "not_configured", "message": "未配置公钥/私钥与存储"}
        res = app.state.store.list_licenses(device_code=device_code, status=status, q=q,
                                            limit=limit, offset=offset)
        return {"ok": True, **res}

    @app.get("/licenses/{jti}")
    async def get_license(jti: str) -> dict[str, Any]:
        if app.state.store is None:
            return {"ok": False, "code": "not_configured", "message": "未配置公钥/私钥与存储"}
        lic = app.state.store.get_license(jti)
        if lic is None:
            return {"ok": False, "code": "not_found", "message": f"未知许可证 {jti}"}
        return {"ok": True, "license": lic, "activations": app.state.store.list_active(jti),
                "events": app.state.store.license_events(jti)}

    @app.post("/licenses/{jti}/renew")
    async def renew_license(jti: str, body: RenewIn) -> dict[str, Any]:
        if app.state.store is None:
            return {"ok": False, "code": "not_configured", "message": "未配置公钥/私钥与存储"}
        if not priv_pem:
            raise HTTPException(status_code=503, detail="未配置 PHONECTL_LICENSE_PRIVATE_KEY（续期需重签 token）")
        days = body.days
        if body.expires_at is None and days is None:
            days = 30
        res = app.state.store.renew_license(
            jti, days=days, expires_at=body.expires_at, plan=body.plan, features=body.features,
            max_devices=body.max_devices, max_concurrency=body.max_concurrency)
        if not res.get("ok"):
            return res
        lic = res["license"]
        try:
            token = issue_license(
                priv_pem, device_code=lic["device_code"], plan=lic["plan"], features=lic["features"],
                expires_at=lic["expires_at"], max_concurrency=lic["max_concurrency"],
                max_devices=lic["max_devices"], jti=jti)
        except LicenseError as exc:
            return {"ok": False, "code": exc.code, "message": exc.message}
        return {"ok": True, "jti": jti, "token": token, "license": lic}

    @app.post("/licenses/{jti}/revoke")
    async def revoke_license(jti: str, body: RevokeIn | None = None) -> dict[str, Any]:
        if app.state.store is None:
            return {"ok": False, "code": "not_configured", "message": "未配置公钥/私钥与存储"}
        res = app.state.store.revoke_license(jti, reason=(body.reason if body else ""))
        if res.get("ok"):
            lic = app.state.store.get_license(jti)
            res["license"] = lic
        return res

    # ---------- 脚本网络验证（卡密 → 启动校验 → 心跳 → 登出；管理端需 X-License-Admin-Token） ----------

    def require_script_admin(token: str | None) -> None:
        if not adm:
            raise HTTPException(status_code=503, detail="未配置 PHONECTL_LICENSE_ADMIN_TOKEN")
        if not token or not _hmac.compare_digest(str(adm), str(token)):
            raise HTTPException(status_code=401, detail="bad_admin_token")

    def script_err(exc: ScriptError) -> HTTPException:
        code = 409 if exc.code == "duplicate_key" else 400
        return HTTPException(status_code=code, detail=f"{exc.code}: {exc.message}")

    @app.post("/script/keys")
    async def script_key_create(body: ScriptKeyIn,
                                x_license_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_script_admin(x_license_admin_token)
        if app.state.script_store is None:
            raise HTTPException(status_code=503, detail="not_configured")
        try:
            out = app.state.script_store.create_key(
                body.script_id, plan=body.plan, days=body.days, expires_at=body.expires_at,
                max_devices=body.max_devices, key=body.key)
        except ScriptError as exc:
            raise script_err(exc) from exc
        return {"ok": True, **out}

    @app.get("/script/keys")
    async def script_key_list(script_id: str | None = None,
                              x_license_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_script_admin(x_license_admin_token)
        if app.state.script_store is None:
            raise HTTPException(status_code=503, detail="not_configured")
        return {"ok": True, "keys": app.state.script_store.list_keys(script_id)}

    @app.post("/script/keys/{key_id}/revoke")
    async def script_key_revoke(key_id: str, body: ScriptRevokeIn | None = None,
                                x_license_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_script_admin(x_license_admin_token)
        if app.state.script_store is None:
            raise HTTPException(status_code=503, detail="not_configured")
        res = app.state.script_store.revoke_key(key_id, reason=(body.reason if body else ""))
        if not res.get("ok"):
            raise HTTPException(status_code=404, detail=res.get("code", "not_found"))
        return res

    @app.get("/script/sessions")
    async def script_sessions(script_id: str | None = None, active_only: bool = False,
                              x_license_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_script_admin(x_license_admin_token)
        if app.state.script_store is None:
            raise HTTPException(status_code=503, detail="not_configured")
        return {"ok": True, "sessions": app.state.script_store.list_sessions(script_id=script_id, active_only=active_only)}

    @app.post("/script/blacklist")
    async def script_blacklist_add(body: ScriptBlacklistIn,
                                   x_license_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_script_admin(x_license_admin_token)
        if app.state.script_store is None:
            raise HTTPException(status_code=503, detail="not_configured")
        res = app.state.script_store.add_blacklist(body.fingerprint, reason=body.reason)
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=res.get("code", "bad_request"))
        return res

    @app.delete("/script/blacklist/{fingerprint}")
    async def script_blacklist_remove(fingerprint: str,
                                      x_license_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_script_admin(x_license_admin_token)
        if app.state.script_store is None:
            raise HTTPException(status_code=503, detail="not_configured")
        return {"ok": True, "removed": app.state.script_store.remove_blacklist(fingerprint)}

    @app.get("/script/blacklist")
    async def script_blacklist_list(x_license_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        require_script_admin(x_license_admin_token)
        if app.state.script_store is None:
            raise HTTPException(status_code=503, detail="not_configured")
        return {"ok": True, "blacklist": app.state.script_store.list_blacklist()}

    @app.post("/script/verify")
    async def script_verify(body: ScriptVerifyIn) -> dict[str, Any]:
        if app.state.script_store is None:
            return {"ok": False, "code": "not_configured", "message": "未配置公钥/私钥与存储"}
        now = _time.time()
        if s_secret:
            if body.timestamp is None or not body.signature:
                return {"ok": False, "code": "bad_request", "message": "未签名请求：需要 timestamp 与 signature"}
            if abs(now - float(body.timestamp)) > 300:
                return {"ok": False, "code": "timestamp_out_of_window", "message": "timestamp 超出 ±300s 窗口"}
            msg = f"{body.script_id}|{body.fingerprint}|{body.nonce}|{body.timestamp}".encode("utf-8")
            expected = _hmac.new(s_secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()
            if not _hmac.compare_digest(expected, str(body.signature).strip().lower()):
                return {"ok": False, "code": "bad_signature", "message": "请求签名校验失败"}
        elif body.timestamp is not None and abs(now - float(body.timestamp)) > 300:
            return {"ok": False, "code": "timestamp_out_of_window", "message": "timestamp 超出 ±300s 窗口"}
        return app.state.script_store.verify(
            script_id=body.script_id, license_key=body.license_key, fingerprint=body.fingerprint,
            nonce=body.nonce, ttl_s=s_ttl)

    @app.post("/script/heartbeat")
    async def script_heartbeat(body: ScriptHeartbeatIn) -> dict[str, Any]:
        if app.state.script_store is None:
            return {"ok": False, "code": "not_configured", "message": "未配置公钥/私钥与存储"}
        return app.state.script_store.heartbeat(session_token=body.session_token, ttl_s=s_ttl)

    @app.post("/script/logout")
    async def script_logout(body: ScriptLogoutIn) -> dict[str, Any]:
        if app.state.script_store is None:
            return {"ok": False, "code": "not_configured", "message": "未配置公钥/私钥与存储"}
        return app.state.script_store.logout(session_token=body.session_token)

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    from phonectl.tls import tls_uvicorn_kwargs

    uvicorn.run(app, host=os.environ.get("PHONECTL_LICENSE_HOST", "127.0.0.1"),
                port=int(os.environ.get("PHONECTL_LICENSE_PORT", "8852")), log_level="info",
                **tls_uvicorn_kwargs())
