package io.phonectl.agent

import android.content.Context
import android.graphics.Color
import android.graphics.PixelFormat
import android.graphics.drawable.GradientDrawable
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.view.WindowManager
import android.webkit.JavascriptInterface
import android.webkit.WebSettings
import android.webkit.WebView
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import org.json.JSONObject
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

/**
 * 悬浮窗 / Toast（M16 UI 模板基础）：需要 SYSTEM_ALERT_WINDOW 权限。
 * 原生 WindowManager overlay（TYPE_APPLICATION_OVERLAY，不可聚焦、可拖动），显示标题+文本，可更新/隐藏。
 */
object OverlayManager {
    private var wm: WindowManager? = null
    private var root: View? = null
    private var titleView: TextView? = null
    private var textView: TextView? = null
    private var buttonsBox: LinearLayout? = null
    private var webView: WebView? = null
    private var params: WindowManager.LayoutParams? = null

    @Volatile
    var mode: String = "none"
        private set

    @Volatile
    var showing: Boolean = false
        private set

    /** HTML 模板的 JS 桥：window.phonectl.emit(event, data) / phonectl.close()。 */
    private class WebBridge {
        @JavascriptInterface
        fun emit(event: String, data: String?): Boolean {
            try {
                AgentRuntime.emitEvent("ui.float.event", JSONObject()
                    .put("event", event).put("data", data ?: ""))
            } catch (_: Exception) {
            }
            return true
        }

        @JavascriptInterface
        fun close(): Boolean {
            hide()
            return true
        }
    }

    fun hasPermission(ctx: Context): Boolean = Settings.canDrawOverlays(ctx)

    private fun onMain(block: () -> Boolean): Boolean {
        if (Looper.myLooper() == Looper.getMainLooper()) return block()
        val latch = CountDownLatch(1)
        val ok = AtomicBoolean(false)
        Handler(Looper.getMainLooper()).post {
            try {
                ok.set(block())
            } finally {
                latch.countDown()
            }
        }
        latch.await(2, TimeUnit.SECONDS)
        return ok.get()
    }

    private fun dp(ctx: Context, v: Int): Int =
        (v * ctx.resources.displayMetrics.density).toInt()

    private fun buildView(ctx: Context): LinearLayout {
        val bg = GradientDrawable().apply {
            setColor(0xCC111827.toInt())
            cornerRadius = dp(ctx, 10).toFloat()
            setStroke(dp(ctx, 1), 0x66FFFFFF)
        }
        val box = LinearLayout(ctx).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundDrawable(bg)
            setPadding(dp(ctx, 12), dp(ctx, 8), dp(ctx, 12), dp(ctx, 8))
        }
        val t = TextView(ctx).apply {
            setTextColor(0xFFFFFFFF.toInt())
            textSize = 13f
            setTypeface(typeface, android.graphics.Typeface.BOLD)
        }
        val b = TextView(ctx).apply {
            setTextColor(0xFFE5E7EB.toInt())
            textSize = 12f
            maxWidth = dp(ctx, 260)
        }
        val btns = LinearLayout(ctx).apply {
            orientation = LinearLayout.HORIZONTAL
            visibility = View.GONE
        }
        box.addView(t)
        box.addView(b)
        box.addView(btns)
        titleView = t
        textView = b
        buttonsBox = btns
        return box
    }

    private fun addButtons(ctx: Context, box: LinearLayout, buttons: List<Pair<String, String>>, hideOnClick: Boolean) {
        box.removeAllViews()
        if (buttons.isEmpty()) {
            box.visibility = View.GONE
            return
        }
        box.visibility = View.VISIBLE
        for ((id, label) in buttons) {
            val btn = TextView(ctx).apply {
                text = label
                textSize = 12f
                setTextColor(0xFFFFFFFF.toInt())
                setTypeface(typeface, android.graphics.Typeface.BOLD)
                setPadding(dp(ctx, 12), dp(ctx, 6), dp(ctx, 12), dp(ctx, 6))
                setBackgroundDrawable(GradientDrawable().apply {
                    setColor(0xFF2563EB.toInt())
                    cornerRadius = dp(ctx, 6).toFloat()
                })
                setOnClickListener {
                    try {
                        AgentRuntime.emitEvent("ui.float.click", org.json.JSONObject()
                            .put("button_id", id).put("text", label))
                    } catch (_: Exception) {
                    }
                    if (hideOnClick) hide()
                }
            }
            val lp = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT,
                LinearLayout.LayoutParams.WRAP_CONTENT,
            ).apply { setMargins(0, dp(ctx, 8), dp(ctx, 8), 0) }
            box.addView(btn, lp)
        }
    }

    fun show(
        ctx: Context,
        title: String,
        text: String,
        x: Int,
        y: Int,
        buttons: List<Pair<String, String>> = emptyList(),
        hideOnClick: Boolean = false,
    ): Boolean {
        if (!hasPermission(ctx)) return false
        return onMain {
            try {
                val w = wm ?: (ctx.getSystemService(Context.WINDOW_SERVICE) as WindowManager).also { wm = it }
                val existing = root
                if (existing != null) {
                    titleView?.text = title
                    textView?.text = text
                    buttonsBox?.let { addButtons(ctx, it, buttons, hideOnClick) }
                    params?.let { p ->
                        p.x = x
                        p.y = y
                        w.updateViewLayout(existing, p)
                    }
                    showing = true
                    mode = "native"
                    return@onMain true
                }
                val v = buildView(ctx) as LinearLayout
                titleView?.text = title
                textView?.text = text
                buttonsBox?.let { addButtons(ctx, it, buttons, hideOnClick) }
                val type = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O)
                    WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY
                else
                    @Suppress("DEPRECATION") WindowManager.LayoutParams.TYPE_PHONE
                val p = WindowManager.LayoutParams(
                    WindowManager.LayoutParams.WRAP_CONTENT,
                    WindowManager.LayoutParams.WRAP_CONTENT,
                    type,
                    WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or
                        WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN,
                    PixelFormat.TRANSLUCENT,
                )
                p.gravity = Gravity.TOP or Gravity.START
                p.x = x
                p.y = y
                // 只让标题栏可拖动，按钮/内容区可正常点击
                val titleForDrag = titleView
                if (titleForDrag != null) {
                    var downX = 0f
                    var downY = 0f
                    var startX = 0
                    var startY = 0
                    titleForDrag.setOnTouchListener { _, ev ->
                        when (ev.action) {
                            MotionEvent.ACTION_DOWN -> {
                                downX = ev.rawX
                                downY = ev.rawY
                                startX = p.x
                                startY = p.y
                                true
                            }
                            MotionEvent.ACTION_MOVE -> {
                                p.x = startX + (ev.rawX - downX).toInt()
                                p.y = startY + (ev.rawY - downY).toInt()
                                try {
                                    w.updateViewLayout(v, p)
                                } catch (_: Exception) {
                                }
                                true
                            }
                            else -> true
                        }
                    }
                }
                w.addView(v, p)
                root = v
                params = p
                showing = true
                mode = "native"
                true
            } catch (e: Exception) {
                android.util.Log.w("PhonectlAgent", "overlay show failed", e)
                false
            }
        }
    }

    /** 渲染 HTML 模板悬浮窗：自定义 HTML/CSS/JS，通过 phonectl.emit(event, data)/phonectl.close() 交互。 */
    fun showHtml(
        ctx: Context,
        title: String,
        html: String,
        widthPx: Int,
        heightPx: Int,
        x: Int,
        y: Int,
        focusable: Boolean = false,
    ): Boolean {
        if (!hasPermission(ctx)) return false
        return onMain {
            try {
                val w = wm ?: (ctx.getSystemService(Context.WINDOW_SERVICE) as WindowManager).also { wm = it }
                // 关闭已有 overlay（native 或 html）
                root?.let {
                    try {
                        w.removeView(it)
                    } catch (_: Exception) {
                    }
                }
                root = null; titleView = null; textView = null; buttonsBox = null; webView = null

                val box = LinearLayout(ctx).apply { orientation = LinearLayout.VERTICAL }
                val bar = TextView(ctx).apply {
                    text = title
                    textSize = 12f
                    setTextColor(0xFFFFFFFF.toInt())
                    setPadding(dp(ctx, 10), dp(ctx, 5), dp(ctx, 10), dp(ctx, 5))
                    setBackgroundDrawable(GradientDrawable().apply {
                        setColor(0xDD111827.toInt())
                        cornerRadius = dp(ctx, 8).toFloat()
                    })
                }
                val wv = WebView(ctx).apply {
                    setBackgroundColor(Color.TRANSPARENT)
                    settings.javaScriptEnabled = true
                    settings.domStorageEnabled = true
                    settings.allowFileAccess = false
                    @Suppress("DEPRECATION")
                    settings.allowUniversalAccessFromFileURLs = false
                    @Suppress("DEPRECATION")
                    settings.allowFileAccessFromFileURLs = false
                    settings.mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
                    addJavascriptInterface(WebBridge(), "phonectl")
                }
                // width/height 参数按 dp 解释（控制面/设计器统一用 dp），换算为物理像素并限制在屏幕内
                val dm = ctx.resources.displayMetrics
                val maxW = (dm.widthPixels - dp(ctx, 8)).coerceAtLeast(dp(ctx, 120))
                val maxH = (dm.heightPixels * 0.82f).toInt()
                val wPx = dp(ctx, widthPx.coerceIn(120, 1400)).coerceAtMost(maxW)
                val hPx = dp(ctx, heightPx.coerceIn(80, 1400)).coerceAtMost(maxH)
                box.addView(bar, LinearLayout.LayoutParams(wPx, LinearLayout.LayoutParams.WRAP_CONTENT))
                box.addView(wv, LinearLayout.LayoutParams(wPx, hPx))

                val type = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O)
                    WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY
                else
                    @Suppress("DEPRECATION") WindowManager.LayoutParams.TYPE_PHONE
                val flags = (if (focusable) 0 else WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE) or
                    WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN
                val p = WindowManager.LayoutParams(
                    WindowManager.LayoutParams.WRAP_CONTENT,
                    WindowManager.LayoutParams.WRAP_CONTENT,
                    type, flags, PixelFormat.TRANSLUCENT,
                )
                p.gravity = Gravity.TOP or Gravity.START
                p.x = x
                p.y = y
                // 标题栏拖动
                var downX = 0f
                var downY = 0f
                var startX = 0
                var startY = 0
                bar.setOnTouchListener { _, ev ->
                    when (ev.action) {
                        MotionEvent.ACTION_DOWN -> {
                            downX = ev.rawX; downY = ev.rawY; startX = p.x; startY = p.y; true
                        }
                        MotionEvent.ACTION_MOVE -> {
                            p.x = startX + (ev.rawX - downX).toInt()
                            p.y = startY + (ev.rawY - downY).toInt()
                            try {
                                w.updateViewLayout(box, p)
                            } catch (_: Exception) {
                            }
                            true
                        }
                        else -> true
                    }
                }
                w.addView(box, p)
                wv.loadDataWithBaseURL(null, html, "text/html; charset=utf-8", "utf-8", null)
                root = box
                titleView = bar
                webView = wv
                params = p
                showing = true
                mode = "html"
                true
            } catch (e: Exception) {
                android.util.Log.w("PhonectlAgent", "overlay html show failed", e)
                false
            }
        }
    }

    fun update(text: String): Boolean {
        return onMain {
            if (mode != "native") return@onMain false
            val tv = textView ?: return@onMain false
            if (!showing) return@onMain false
            tv.text = text
            true
        }
    }

    fun hide(): Boolean {
        return onMain {
            val v = root ?: return@onMain false
            try {
                wm?.removeView(v)
            } catch (_: Exception) {
            }
            root = null
            titleView = null
            textView = null
            buttonsBox = null
            webView = null
            params = null
            showing = false
            mode = "none"
            true
        }
    }

    fun toast(ctx: Context, text: String): Boolean {
        Handler(Looper.getMainLooper()).post {
            try {
                Toast.makeText(ctx.applicationContext, text, Toast.LENGTH_SHORT).show()
            } catch (_: Exception) {
            }
        }
        return true
    }
}
