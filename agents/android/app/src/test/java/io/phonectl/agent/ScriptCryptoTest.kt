package io.phonectl.agent

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test

class ScriptCryptoTest {
    // 由 Python phonectl.script_crypto.encrypt_source(src, "sec-test") 生成的向量
    private val token = "PCE1:cr+GQekTTd5/BKRts2z9ksubjhH3y3MXnrmmNhB44KHdcGxDgFGS10U0zV8Z+W9s9dKPRPQDbOsA1vMe3fz4"
    private val plain = "console.log('enc-ok'); params.a * 2"

    @Test
    fun decryptsPythonVector() {
        assertEquals(plain, ScriptCrypto.decrypt(token, "sec-test"))
    }

    @Test
    fun plainSourcePassesThrough() {
        assertEquals("1 + 2", ScriptCrypto.decrypt("1 + 2", ""))
        assertTrue(!ScriptCrypto.isEncrypted("1 + 2"))
        assertTrue(ScriptCrypto.isEncrypted(token))
    }

    @Test
    fun wrongKeyOrTamperedCiphertextFails() {
        try {
            ScriptCrypto.decrypt(token, "other-key")
            fail("expected failure")
        } catch (e: IllegalArgumentException) {
            assertTrue(e.message!!.contains("解密失败"))
        }
        // 篡改最后一个字符使 base64 解码可能失败或 tag 校验失败
        val tampered = token.dropLast(1) + (if (token.last() == 'A') 'B' else 'A')
        try {
            ScriptCrypto.decrypt(tampered, "sec-test")
            fail("expected failure")
        } catch (e: IllegalArgumentException) {
            assertTrue(e.message!!.contains("非法") || e.message!!.contains("解密失败"))
        }
    }

    @Test
    fun blankKeyRejectsEncryptedScript() {
        try {
            ScriptCrypto.decrypt(token, "")
            fail("expected failure")
        } catch (e: IllegalArgumentException) {
            assertTrue(e.message!!.contains("未配置解密密钥"))
        }
    }
}
