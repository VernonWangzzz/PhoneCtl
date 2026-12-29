"""JS 脚本加密（AES-256-GCM，共享密钥派生于 SHA-256(secret)）。

格式：`PCE1:` + base64(nonce[12] || ciphertext || tag[16])。
Android Agent 端由 `ScriptCrypto.kt` 解密，要求 APK 构建时传 `-PphonectlScriptKey=<secret>`；
控制面通过环境变量 `PHONECTL_SCRIPT_KEY`（或 Config.script_key）加密下发。
注意：这是防静态读取/篡改的混淆级保护；密钥内嵌 APK，不能替代服务端访问控制。
"""
from __future__ import annotations

import base64
import hashlib
import os

PREFIX = "PCE1:"


class ScriptCryptoError(ValueError):
    pass


def _key(secret: str) -> bytes:
    if not secret:
        raise ScriptCryptoError("脚本加密密钥为空（设置 PHONECTL_SCRIPT_KEY / -PphonectlScriptKey）")
    return hashlib.sha256(secret.encode("utf-8")).digest()


def is_encrypted(source: str) -> bool:
    return bool(source) and source.startswith(PREFIX)


def encrypt_source(source: str, secret: str) -> str:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce = os.urandom(12)
    ct = AESGCM(_key(secret)).encrypt(nonce, source.encode("utf-8"), None)
    return PREFIX + base64.b64encode(nonce + ct).decode("ascii")


def decrypt_source(token: str, secret: str) -> str:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if not is_encrypted(token):
        raise ScriptCryptoError("不是 PCE1 加密脚本")
    try:
        raw = base64.b64decode(token[len(PREFIX):], validate=True)
    except Exception as exc:  # noqa: BLE001
        raise ScriptCryptoError(f"密文 base64 非法: {exc}") from exc
    if len(raw) < 12 + 16:
        raise ScriptCryptoError("密文过短")
    nonce, ct = raw[:12], raw[12:]
    try:
        pt = AESGCM(_key(secret)).decrypt(nonce, ct, None)
    except Exception as exc:  # noqa: BLE001
        raise ScriptCryptoError("解密失败（密钥不匹配或密文被篡改）") from exc
    return pt.decode("utf-8")
