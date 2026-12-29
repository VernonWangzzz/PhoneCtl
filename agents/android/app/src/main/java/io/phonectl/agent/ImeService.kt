package io.phonectl.agent

import android.inputmethodservice.InputMethodService
import android.util.Log
import android.view.View

/**
 * 自定义输入法（M15/M16）：无键盘 UI 的程序化输入服务（ADBKeyboard 替代）。
 * 通过 `adb shell ime enable io.phonectl.agent/.ImeService && ime set io.phonectl.agent/.ImeService` 启用后，
 * `ui.text` / JS `text()` 在 ACTION_SET_TEXT 失败时可用 InputConnection.commitText 直接输入任意 Unicode 文本。
 */
class ImeService : InputMethodService() {
    companion object {
        @Volatile
        var instance: ImeService? = null
    }

    override fun onCreate() {
        super.onCreate()
        instance = this
    }

    override fun onDestroy() {
        if (instance === this) instance = null
        super.onDestroy()
    }

    /** 不显示软键盘界面，只保留 InputConnection。 */
    override fun onEvaluateInputViewShown(): Boolean = false

    override fun onCreateInputView(): View? = null

    fun hasConnection(): Boolean = currentInputConnection != null

    fun commitText(text: String): Boolean {
        val ic = currentInputConnection ?: return false
        return try {
            ic.commitText(text, 1)
            true
        } catch (e: Exception) {
            Log.w("PhonectlAgent", "ime commitText failed", e)
            false
        }
    }

    fun deleteBackward(count: Int = 1): Boolean {
        val ic = currentInputConnection ?: return false
        return try {
            ic.deleteSurroundingText(count, 0)
            true
        } catch (_: Exception) {
            false
        }
    }
}
