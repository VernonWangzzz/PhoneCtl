package io.phonectl.agent

import java.security.MessageDigest
import java.util.Base64
import javax.crypto.Cipher
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.SecretKeySpec

/**
 * JS 脚本 AES-256-GCM 解密（与控制面 phonectl/script_crypto.py 兼容）。
 * 格式：`PCE1:` + base64(nonce[12] || ciphertext || tag[16])；密钥 = SHA-256(secret)。
 * 密钥来自 BuildConfig.PHONECTL_SCRIPT_KEY（构建参数 -PphonectlScriptKey）。
 */
object ScriptCrypto {
    const val PREFIX = "PCE1:"

    fun isEncrypted(source: String): Boolean = source.startsWith(PREFIX)

    private fun keyBytes(secret: String): ByteArray =
        MessageDigest.getInstance("SHA-256").digest(secret.toByteArray(Charsets.UTF_8))

    /** 非加密源码原样返回；PCE1 密文解密为明文源码。 */
    fun decrypt(source: String, secret: String): String {
        if (!isEncrypted(source)) return source
        if (secret.isBlank()) {
            throw IllegalArgumentException("脚本已加密，但 APK 未配置解密密钥（构建参数 -PphonectlScriptKey）")
        }
        val raw = try {
            Base64.getDecoder().decode(source.removePrefix(PREFIX))
        } catch (e: Exception) {
            throw IllegalArgumentException("脚本密文 base64 非法")
        }
        if (raw.size < 12 + 16) throw IllegalArgumentException("脚本密文过短")
        val nonce = raw.copyOfRange(0, 12)
        val ct = raw.copyOfRange(12, raw.size)
        val pt = try {
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.DECRYPT_MODE, SecretKeySpec(keyBytes(secret), "AES"),
                GCMParameterSpec(128, nonce))
            cipher.doFinal(ct)
        } catch (e: Exception) {
            throw IllegalArgumentException("脚本解密失败（密钥不匹配或密文被篡改）")
        }
        return String(pt, Charsets.UTF_8)
    }
}
