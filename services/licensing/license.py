"""离线 License 签发/校验（Ed25519，紧凑 token 格式）。

格式：`PCL1.<base64url(payload_json)>.<base64url(signature)>`
签名对象：`b"PCL1." + payload_b64`，Ed25519 签名覆盖 payload（无外部依赖除 cryptography）。
payload: {v:1, jti, device_code, plan, features:[...], max_concurrency, max_devices, issued_at, expires_at}
时间均为 UTC ISO8601（`expires_at` 必须晚于 issued_at）。
"""
from __future__ import annotations

import base64
import binascii
import json
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

PREFIX = "PCL1"


class LicenseError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def _b64e(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64d(data: str) -> bytes:
    pad = "=" * (-len(data) % 4)
    try:
        return base64.urlsafe_b64decode(data + pad)
    except (binascii.Error, ValueError) as exc:
        raise LicenseError("bad_encoding", f"base64url 非法: {exc}") from exc


def generate_keypair() -> tuple[str, str]:
    """返回 (private_key_pem, public_key_pem) 字符串。"""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    key = Ed25519PrivateKey.generate()
    priv = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption()).decode("ascii")
    pub = key.public_key().public_bytes(serialization.Encoding.PEM,
                                        serialization.PublicFormat.SubjectPublicKeyInfo).decode("ascii")
    return priv, pub


def _utcnow(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    return now if now.tzinfo else now.replace(tzinfo=timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse_iso(s: str) -> datetime:
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)
    except Exception as exc:  # noqa: BLE001
        raise LicenseError("bad_payload", f"时间格式非法: {s!r}") from exc


def issue_license(
    private_key_pem: str,
    *,
    device_code: str,
    plan: str = "pro",
    features: list[str] | None = None,
    days: int | None = None,
    expires_at: datetime | str | None = None,
    max_concurrency: int = 1,
    max_devices: int = 1,
    issued_at: datetime | None = None,
    jti: str | None = None,
) -> str:
    """签发离线 license token；days 与 expires_at 二选一（都不给默认 30 天）。"""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    device_code = (device_code or "").strip()
    if not device_code:
        raise LicenseError("bad_request", "device_code 不能为空")
    if days is not None and expires_at is not None:
        raise LicenseError("bad_request", "days 与 expires_at 只能给一个")
    now = _utcnow(issued_at)
    if expires_at is None:
        days = 30 if days is None else int(days)
        if days <= 0:
            raise LicenseError("bad_request", "days 必须 > 0")
        exp = now + timedelta(days=days)
    elif isinstance(expires_at, str):
        exp = _parse_iso(expires_at)
    else:
        exp = _utcnow(expires_at)
    if exp <= now:
        raise LicenseError("bad_request", "expires_at 必须晚于签发时间")
    payload = {
        "v": 1,
        "jti": jti or uuid.uuid4().hex,
        "device_code": device_code,
        "plan": plan,
        "features": list(features or []),
        "max_concurrency": int(max_concurrency),
        "max_devices": int(max_devices),
        "issued_at": _iso(now),
        "expires_at": _iso(exp),
    }
    p_b64 = _b64e(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    try:
        key = serialization.load_pem_private_key(private_key_pem.encode("ascii"), password=None)
    except Exception as exc:  # noqa: BLE001
        raise LicenseError("bad_key", f"私钥格式非法: {type(exc).__name__}") from exc
    if not isinstance(key, Ed25519PrivateKey):
        raise LicenseError("bad_key", "私钥不是 Ed25519")
    signing_input = f"{PREFIX}.{p_b64}".encode("ascii")
    sig = key.sign(signing_input)
    return f"{PREFIX}.{p_b64}.{_b64e(sig)}"


def decode_license(token: str) -> dict[str, Any]:
    """仅解析 payload（不验签；验签请用 verify_license）。"""
    parts = (token or "").strip().split(".")
    if len(parts) != 3 or parts[0] != PREFIX:
        raise LicenseError("bad_format", "token 格式应为 PCL1.<payload>.<signature>")
    try:
        raw = _b64d(parts[1]).decode("utf-8")
        payload = json.loads(raw)
    except LicenseError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise LicenseError("bad_payload", f"payload 解析失败: {exc}") from exc
    if not isinstance(payload, dict):
        raise LicenseError("bad_payload", "payload 不是 JSON 对象")
    return payload


def verify_license(
    token: str,
    public_key_pem: str,
    *,
    device_code: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """校验签名/过期/设备码；通过返回 payload，否则抛 LicenseError(code)。"""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    parts = (token or "").strip().split(".")
    if len(parts) != 3 or parts[0] != PREFIX:
        raise LicenseError("bad_format", "token 格式应为 PCL1.<payload>.<signature>")
    p_b64, s_b64 = parts[1], parts[2]
    try:
        pub = serialization.load_pem_public_key(public_key_pem.encode("ascii"))
    except Exception as exc:  # noqa: BLE001
        raise LicenseError("bad_key", f"公钥格式非法: {type(exc).__name__}") from exc
    if not isinstance(pub, Ed25519PublicKey):
        raise LicenseError("bad_key", "公钥不是 Ed25519")
    sig = _b64d(s_b64)
    try:
        pub.verify(sig, f"{PREFIX}.{p_b64}".encode("ascii"))
    except Exception as exc:  # noqa: BLE001
        raise LicenseError("bad_signature", "签名校验失败（篡改或密钥不匹配）") from exc
    payload = decode_license(token)
    if payload.get("v") != 1:
        raise LicenseError("bad_version", f"不支持的 license 版本: {payload.get('v')}")
    exp = _parse_iso(str(payload.get("expires_at") or ""))
    issued = _parse_iso(str(payload.get("issued_at") or ""))
    cur = _utcnow(now)
    if cur < issued - timedelta(minutes=5):
        raise LicenseError("not_yet_valid", "license 尚未生效")
    if cur >= exp:
        raise LicenseError("expired", f"license 已过期（{payload.get('expires_at')}）")
    if device_code is not None and str(payload.get("device_code") or "") != str(device_code):
        raise LicenseError("device_mismatch", "设备码不匹配")
    return payload


def license_expires_soon(payload: dict[str, Any], *, days: int = 7, now: datetime | None = None) -> bool:
    exp = _parse_iso(str(payload.get("expires_at") or ""))
    return (_utcnow(now) + timedelta(days=days)) >= exp
