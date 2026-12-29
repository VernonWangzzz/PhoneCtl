from __future__ import annotations

import pytest

from phonectl.script_crypto import (
    PREFIX,
    ScriptCryptoError,
    decrypt_source,
    encrypt_source,
    is_encrypted,
)


def test_encrypt_decrypt_roundtrip_and_prefix():
    token = encrypt_source("console.log('hi'); params.a + 1", "sec-1")
    assert is_encrypted(token) and token.startswith(PREFIX)
    assert decrypt_source(token, "sec-1") == "console.log('hi'); params.a + 1"
    # 同一明文每次 nonce 不同 → 密文不同
    assert encrypt_source("x", "sec-1") != encrypt_source("x", "sec-1")


def test_decrypt_rejects_wrong_key_and_tampered_and_empty_key():
    token = encrypt_source("1 + 2", "sec-1")
    with pytest.raises(ScriptCryptoError):
        decrypt_source(token, "sec-2")
    tampered = token[:-2] + ("AA" if not token.endswith("AA") else "BB")
    with pytest.raises(ScriptCryptoError):
        decrypt_source(tampered, "sec-1")
    with pytest.raises(ScriptCryptoError):
        encrypt_source("1", "")
    with pytest.raises(ScriptCryptoError):
        decrypt_source("not-encrypted", "sec-1")
