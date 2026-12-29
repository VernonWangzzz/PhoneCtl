package io.phonectl.agent

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.GestureDescription
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.graphics.Bitmap
import android.graphics.Path
import android.graphics.Rect
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.util.DisplayMetrics
import android.view.Display
import android.view.WindowManager
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import java.io.ByteArrayOutputStream
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.math.max
import kotlin.math.roundToInt

data class AgentSnapshot(
    val width: Int,
    val height: Int,
    val nodes: List<NodeRec>,
    val screenText: String,
)

/** Android 无障碍 Agent：读节点树 + dispatchGesture 点/滑 + 输入文本 + 全局按键。 */
class AccessibilityAgent : AccessibilityService() {
    companion object {
        @Volatile
        var instance: AccessibilityAgent? = null

        /** 无障碍服务被系统短暂解绑/重连时等待恢复，避免瞬间 503。 */
        fun awaitInstance(timeoutMs: Long = 2000L): AccessibilityAgent? {
            instance?.let { return it }
            val end = SystemClock.uptimeMillis() + timeoutMs
            while (SystemClock.uptimeMillis() < end) {
                try {
                    Thread.sleep(50)
                } catch (e: InterruptedException) {
                    Thread.currentThread().interrupt()
                    break
                }
                instance?.let { return it }
            }
            return instance
        }
    }

    override fun onServiceConnected() {
        super.onServiceConnected()
        instance = this
    }

    override fun onDestroy() {
        if (instance === this) instance = null
        super.onDestroy()
    }

    override fun onAccessibilityEvent(event: AccessibilityEvent?) {}
    override fun onInterrupt() {}

    fun screenSize(): Pair<Int, Int> {
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            val wm = getSystemService(Context.WINDOW_SERVICE) as WindowManager
            val b = wm.currentWindowMetrics.bounds
            b.width() to b.height()
        } else {
            val dm = DisplayMetrics()
            val wm = getSystemService(Context.WINDOW_SERVICE) as WindowManager
            @Suppress("DEPRECATION")
            wm.defaultDisplay.getRealMetrics(dm)
            dm.widthPixels to dm.heightPixels
        }
    }

    fun snapshot(): AgentSnapshot {
        val nodes = ArrayList<NodeRec>()
        val texts = ArrayList<String>()
        val rawNodes = ArrayList<AccessibilityNodeInfo>()
        fun walk(node: AccessibilityNodeInfo?, depth: Int) {
            if (node == null || depth > 40 || nodes.size >= 2000) return
            val type = node.className?.toString()?.substringAfterLast('.') ?: ""
            val rawText = node.text?.toString()?.trim().orEmpty()
            val desc = node.contentDescription?.toString()?.trim().orEmpty()
            val label = if (rawText.isNotEmpty()) rawText else desc
            val name = node.viewIdResourceName ?: ""
            val r = Rect()
            node.getBoundsInScreen(r)
            val clickable = node.isClickable
            val include = label.isNotEmpty() || name.isNotEmpty() || clickable
            if (include && r.width() > 0 && r.height() > 0) {
                if (label.isNotEmpty()) texts.add(label)
                nodes.add(
                    NodeRec(
                        type = type,
                        label = label,
                        name = name,
                        value = rawText,
                        rect = listOf(r.left, r.top, max(1, r.width()), max(1, r.height())),
                        clickable = clickable,
                        enabled = node.isEnabled,
                        visible = node.isVisibleToUser,
                    )
                )
                rawNodes.add(node)
            }
            for (i in 0 until node.childCount) walk(node.getChild(i), depth + 1)
        }
        walk(rootInActiveWindow, 0)
        val (w, h) = screenSize()
        return AgentSnapshot(w, h, nodes, texts.joinToString(" "))
    }

    private fun px(value: Double, total: Int, norm: Boolean): Float =
        (if (norm) value * total else value).roundToInt().toFloat()

    private fun dispatch(gesture: GestureDescription): Boolean {
        val latch = CountDownLatch(1)
        val ok = AtomicBoolean(false)
        val handler = Handler(Looper.getMainLooper())
        handler.post {
            try {
                val accepted = dispatchGesture(
                    gesture,
                    object : GestureResultCallback() {
                        override fun onCompleted(g: GestureDescription?) {
                            ok.set(true)
                            latch.countDown()
                        }

                        override fun onCancelled(g: GestureDescription?) {
                            ok.set(false)
                            latch.countDown()
                        }
                    },
                    handler
                )
                if (!accepted) {
                    ok.set(false)
                    latch.countDown()
                }
            } catch (e: Exception) {
                ok.set(false)
                latch.countDown()
            }
        }
        latch.await(3, TimeUnit.SECONDS)
        return ok.get()
    }

    fun tapNorm(x: Double, y: Double, norm: Boolean = true): Boolean {
        val (w, h) = screenSize()
        val path = Path().apply {
            moveTo(px(x, w, norm), px(y, h, norm))
        }
        val stroke = GestureDescription.StrokeDescription(path, 0, 60)
        return dispatch(GestureDescription.Builder().addStroke(stroke).build())
    }

    fun swipeNorm(x1: Double, y1: Double, x2: Double, y2: Double, durationMs: Int, norm: Boolean = true): Boolean {
        val (w, h) = screenSize()
        val path = Path().apply {
            moveTo(px(x1, w, norm), px(y1, h, norm))
            lineTo(px(x2, w, norm), px(y2, h, norm))
        }
        val stroke = GestureDescription.StrokeDescription(path, 0, durationMs.coerceIn(50, 10000).toLong())
        return dispatch(GestureDescription.Builder().addStroke(stroke).build())
    }

    /** 长按（同一坐标持续 durationMs）。 */
    fun longPressNorm(x: Double, y: Double, durationMs: Int = 600, norm: Boolean = true): Boolean {
        val (w, h) = screenSize()
        val path = Path().apply { moveTo(px(x, w, norm), px(y, h, norm)) }
        val stroke = GestureDescription.StrokeDescription(path, 0, durationMs.coerceIn(300, 5000).toLong())
        return dispatch(GestureDescription.Builder().addStroke(stroke).build())
    }

    fun currentPackage(): String = rootInActiveWindow?.packageName?.toString() ?: ""

    fun pressKey(key: String): Boolean {
        val action = when (key.lowercase()) {
            "home" -> GLOBAL_ACTION_HOME
            "back" -> GLOBAL_ACTION_BACK
            "recents", "recent" -> GLOBAL_ACTION_RECENTS
            "notifications", "notification" -> GLOBAL_ACTION_NOTIFICATIONS
            "quick_settings", "quicksettings" -> GLOBAL_ACTION_QUICK_SETTINGS
            else -> return false
        }
        return performGlobalAction(action)
    }

    fun setText(text: String): Boolean {
        val root = rootInActiveWindow ?: return false
        val focus = root.findFocus(AccessibilityNodeInfo.FOCUS_INPUT)
            ?: root.findFocus(AccessibilityNodeInfo.FOCUS_ACCESSIBILITY)
            ?: return false
        val args = Bundle()
        args.putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, text)
        return focus.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args)
    }

    /** 输入文本：优先 ACTION_SET_TEXT；其次自定义 IME commitText；最后剪贴板 + ACTION_PASTE。 */
    fun typeText(text: String): Boolean {
        if (setText(text)) return true
        val ime = ImeService.instance
        if (ime != null && ime.hasConnection() && ime.commitText(text)) return true
        return try {
            val cm = getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
            cm.setPrimaryClip(ClipData.newPlainText("phonectl", text))
            val root = rootInActiveWindow ?: return false
            val focus = root.findFocus(AccessibilityNodeInfo.FOCUS_INPUT)
                ?: root.findFocus(AccessibilityNodeInfo.FOCUS_ACCESSIBILITY)
                ?: return false
            focus.performAction(AccessibilityNodeInfo.ACTION_PASTE)
        } catch (e: Exception) {
            android.util.Log.w("PhonectlAgent", "typeText paste fallback failed", e)
            false
        }
    }

    private val shotLock = Any()
    private var lastShotBmp: Bitmap? = null
    private var lastShotAt = 0L

    /** 获取当前屏幕 Bitmap（1.2s 内复用缓存；系统限制两次 takeScreenshot 间隔 ~1s）。 */
    fun grabBitmap(): Bitmap? {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.R) return null
        synchronized(shotLock) {
            val now = android.os.SystemClock.elapsedRealtime()
            val cached = lastShotBmp
            if (cached != null && now - lastShotAt < 1200L) return cached
            val fresh = takeScreenshotBitmap() ?: return null
            lastShotBmp = fresh
            lastShotAt = android.os.SystemClock.elapsedRealtime()
            return fresh
        }
    }

    /** Android 11+ 无障碍直接截图（无需 MediaProjection 授权弹窗）；返回 Triple(bytes, w, h)。
     *  系统限制两次 takeScreenshot 至少间隔 ~1s（否则 errorCode=3），1.2s 内复用上一张位图并重编码。 */
    fun captureScreenshot(png: Boolean, quality: Int): Triple<ByteArray, Int, Int>? {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.R) return null
        val bmp: Bitmap = grabBitmap() ?: return null
        val out = ByteArrayOutputStream()
        val ok = if (png) {
            bmp.compress(Bitmap.CompressFormat.PNG, 100, out)
        } else {
            bmp.compress(Bitmap.CompressFormat.JPEG, quality.coerceIn(10, 100), out)
        }
        if (!ok) return null
        return Triple(out.toByteArray(), bmp.width, bmp.height)
    }

    private fun takeScreenshotBitmap(): Bitmap? {
        val latch = CountDownLatch(1)
        var bitmap: Bitmap? = null
        var failCode = -1
        val executor = Executors.newSingleThreadExecutor()
        try {
            takeScreenshot(
                Display.DEFAULT_DISPLAY,
                executor,
                object : TakeScreenshotCallback {
                    override fun onSuccess(result: ScreenshotResult) {
                        try {
                            val hb = result.hardwareBuffer
                            val colorSpace = result.colorSpace
                            val wrapped = Bitmap.wrapHardwareBuffer(hb, colorSpace)
                            bitmap = wrapped?.copy(Bitmap.Config.ARGB_8888, false)
                            hb.close()
                        } catch (e: Exception) {
                            android.util.Log.w("PhonectlAgent", "wrap screenshot failed", e)
                            bitmap = null
                        } finally {
                            latch.countDown()
                        }
                    }

                    override fun onFailure(errorCode: Int) {
                        failCode = errorCode
                        bitmap = null
                        latch.countDown()
                    }
                }
            )
            latch.await(4, TimeUnit.SECONDS)
        } catch (e: Exception) {
            android.util.Log.w("PhonectlAgent", "takeScreenshot threw", e)
            return null
        } finally {
            executor.shutdownNow()
        }
        val bmp = bitmap
        if (bmp == null) {
            android.util.Log.w("PhonectlAgent", "takeScreenshot failed code=$failCode")
            return null
        }
        return bmp
    }
}
