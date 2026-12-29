package io.phonectl.agent

import android.content.Context
import android.content.Intent
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString.Companion.toByteString
import org.json.JSONArray
import org.json.JSONObject
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

/**
 * Agent RPC v1 客户端（S0-5/S0-6 最小实现）：
 * OkHttp WebSocket 连接控制面 `/agent/v2/ws?token=...`，hello 注册后在 JS 线程处理 call 并回 result。
 * 支持：device.info / device.screen_size / device.observe / ui.tap / ui.swipe / ui.text / ui.press /
 * app.launch / device.repair；JS 运行时 PoC 方法 js.eval。
 */
object AgentRuntime {
    private const val VERSION = "0.1.0"
    private val client = OkHttpClient.Builder()
        .pingInterval(20, TimeUnit.SECONDS)
        .build()

    @Volatile
    private var started = false
    @Volatile
    private var ws: WebSocket? = null
    @Volatile
    private var reconnecting = false
    @Volatile
    private var statusText = "未启动"
    internal lateinit var appContext: Context
    private var listener: ((String) -> Unit)? = null
    private val js by lazy { JsRuntime(AgentJsHost()) }
    private var streamer: ScreenStreamer? = null
    private val reverseSeq = AtomicInteger(0)
    private val pendingReverse = ConcurrentHashMap<String, ReversePending>()

    private class ReversePending(val latch: CountDownLatch) {
        @Volatile
        var result: JSONObject? = null
    }

    /** Agent → 控制面反向 RPC（如 vision.ocr / vision.findImage）；超时/断线返回 null。 */
    internal fun callServer(method: String, params: JSONObject, timeoutMs: Long = 30000): JSONObject? {
        val socket = ws ?: return null
        val id = "agent-${reverseSeq.incrementAndGet()}"
        val pending = ReversePending(CountDownLatch(1))
        pendingReverse[id] = pending
        val msg = JSONObject()
            .put("type", "call")
            .put("id", id)
            .put("method", method)
            .put("params", params)
            .put("timeout_ms", timeoutMs)
        if (!socket.send(msg.toString())) {
            pendingReverse.remove(id)
            return null
        }
        return try {
            if (!pending.latch.await(timeoutMs.coerceAtLeast(500L), TimeUnit.MILLISECONDS)) null else pending.result
        } catch (_: InterruptedException) {
            null
        } finally {
            pendingReverse.remove(id)
        }
    }

    private fun resolveReverse(msg: JSONObject) {
        val id = msg.optString("id")
        val pending = pendingReverse.remove(id) ?: return
        pending.result = msg
        pending.latch.countDown()
    }

    private fun failPendingReverse() {
        val keys = pendingReverse.keys.toList()
        for (k in keys) {
            pendingReverse.remove(k)?.let {
                it.result = null
                it.latch.countDown()
            }
        }
    }

    fun currentStatus(): String = statusText

    /** 用 MediaProjection 授权结果启动 H.264 推流（二进制帧走当前 WS）。 */
    fun startProjection(resultCode: Int, data: Intent): Boolean {
        val s = streamer ?: ScreenStreamer(
            appContext,
            send = { kind, flags, width, height, seq, payload ->
                sendBinary(kind, flags, width, height, seq, payload)
            }
        ).also { streamer = it }
        return s.start(resultCode, data)
    }

    private fun sendBinary(kind: Int, flags: Int, width: Int, height: Int, seq: Int, payload: ByteArray): Boolean {
        val socket = ws ?: return false
        val header = ByteBuffer.allocate(20).order(ByteOrder.BIG_ENDIAN)
        header.put(kind.toByte())
        header.put(flags.toByte())
        header.putShort(0)
        header.putInt(width)
        header.putInt(height)
        header.putInt(seq)
        header.putInt(payload.size)
        val frame = ByteArray(20 + payload.size)
        System.arraycopy(header.array(), 0, frame, 0, 20)
        System.arraycopy(payload, 0, frame, 20, payload.size)
        return socket.send(frame.toByteString())
    }

    internal fun emitEvent(event: String, payload: JSONObject) {
        val socket = ws ?: return
        try {
            socket.send(JSONObject()
                .put("type", "event")
                .put("event", event)
                .put("device_id", deviceId())
                .put("payload", payload)
                .toString())
        } catch (_: Exception) {
        }
    }

    internal class AgentJsHost(private val scriptId: String? = null) : JsHost {
        override fun tap(x: Double, y: Double): Boolean =
            AccessibilityAgent.instance?.tapNorm(x, y, true) ?: false

        override fun longTap(x: Double, y: Double, durationMs: Double): Boolean =
            AccessibilityAgent.instance?.longPressNorm(x, y, durationMs.toInt(), true) ?: false

        override fun swipe(x1: Double, y1: Double, x2: Double, y2: Double): Boolean =
            AccessibilityAgent.instance?.swipeNorm(x1, y1, x2, y2, 300, true) ?: false

        override fun log(line: String) {
            android.util.Log.i("PhonectlAgent", line)
            val payload = JSONObject().put("line", line)
            if (scriptId != null) payload.put("script_id", scriptId)
            emitEvent("log", payload)
        }

        override fun screenText(): String =
            AccessibilityAgent.instance?.snapshot()?.screenText ?: ""

        override fun findNode(selectorJson: String, timeoutMs: Double): String {
            val sel = try {
                JSONObject(selectorJson)
            } catch (e: Exception) {
                throw IllegalArgumentException("选择器不是合法 JSON: $selectorJson")
            }
            val hit = AgentRuntime.findOne(sel, timeoutMs.toLong()) ?: return ""
            return AgentRuntime.nodeToJson(hit).toString()
        }

        override fun clickNode(selectorJson: String, timeoutMs: Double): Boolean {
            val inst = AccessibilityAgent.awaitInstance() ?: throw SecurityException("无障碍服务未开启")
            val sel = try {
                JSONObject(selectorJson)
            } catch (e: Exception) {
                throw IllegalArgumentException("选择器不是合法 JSON: $selectorJson")
            }
            val hit = AgentRuntime.findOne(sel, timeoutMs.toLong()) ?: return false
            val (w, h) = inst.screenSize()
            val r = hit.rect
            return inst.tapNorm((r[0] + r[2] / 2.0) / w, (r[1] + r[3] / 2.0) / h, true)
        }

        override fun clickText(text: String, timeoutMs: Double): Boolean {
            val inst = AccessibilityAgent.awaitInstance() ?: throw SecurityException("无障碍服务未开启")
            val hit = AgentRuntime.findTextNode(text, timeoutMs.toLong()) ?: return false
            val (w, h) = inst.screenSize()
            val r = hit.rect
            return inst.tapNorm((r[0] + r[2] / 2.0) / w, (r[1] + r[3] / 2.0) / h, true)
        }

        override fun waitText(text: String, timeoutMs: Double): Boolean =
            AgentRuntime.findTextNode(text, timeoutMs.toLong()) != null

        override fun text(value: String): Boolean =
            AccessibilityAgent.instance?.typeText(value) ?: false

        override fun press(key: String): Boolean =
            AccessibilityAgent.instance?.pressKey(key) ?: false

        override fun launch(pkg: String): Boolean = AgentRuntime.launchApp(pkg)

        override fun sleep(ms: Double): Boolean {
            try {
                Thread.sleep(ms.toLong().coerceIn(0L, 60000L))
            } catch (_: InterruptedException) {
            }
            return true
        }

        override fun currentPackage(): String =
            AccessibilityAgent.instance?.currentPackage() ?: ""

        override fun findColor(color: String, tolerance: Double, roiJson: String): String {
            val p = JSONObject().put("color", color).put("tolerance", tolerance.toInt())
            if (roiJson.isNotBlank()) p.put("roi", JSONArray(roiJson))
            return AgentRuntime.findColorResult(p).toString()
        }

        override fun findMultiColor(colorsJson: String, tolerance: Double, roiJson: String): String {
            val p = JSONObject().put("colors", JSONArray(colorsJson)).put("tolerance", tolerance.toInt())
            if (roiJson.isNotBlank()) p.put("roi", JSONArray(roiJson))
            return AgentRuntime.findMultiColorResult(p).toString()
        }

        override fun floatShow(title: String, text: String): Boolean =
            OverlayManager.show(AgentRuntime.appContext, title, text, 36, 240)

        override fun floatShowButtons(title: String, text: String, buttonsJson: String): Boolean =
            AgentRuntime.showFloatWithButtons(title, text, buttonsJson)

        override fun floatShowHtml(title: String, html: String, width: Double, height: Double): Boolean =
            OverlayManager.showHtml(AgentRuntime.appContext, title, html,
                width.toInt().coerceAtLeast(120), height.toInt().coerceAtLeast(80), 60, 300)

        override fun floatUpdate(text: String): Boolean = OverlayManager.update(text)

        override fun floatHide(): Boolean = OverlayManager.hide()

        override fun toast(text: String): Boolean = OverlayManager.toast(AgentRuntime.appContext, text)

        override fun ocr(lang: String): String {
            val p = JSONObject()
            if (lang.isNotBlank()) p.put("lang", lang)
            return AgentRuntime.ocrResult(p).toString()
        }

        override fun findImage(templateB64: String, threshold: Double, roiJson: String): String {
            val p = JSONObject().put("template_b64", templateB64).put("threshold", threshold)
            if (roiJson.isNotBlank()) p.put("roi", JSONArray(roiJson))
            return AgentRuntime.findImageResult(p).toString()
        }

        override fun setClipboard(text: String): Boolean = DeviceBridge.setClipboard(text)
        override fun getClipboard(): String = DeviceBridge.getClipboard()
        override fun openUrl(url: String): Boolean = DeviceBridge.openUrl(url)
        override fun pushGallery(filename: String, mime: String, dataB64: String): Boolean {
            DeviceBridge.pushGallery(filename, mime, dataB64)
            return true
        }
        override fun filePush(path: String, dataB64: String): Boolean =
            DeviceBridge.filePush(path, dataB64).optBoolean("ok")
        override fun filePull(path: String): String =
            DeviceBridge.filePull(path).getString("data_b64")
        override fun fileList(path: String): String =
            DeviceBridge.fileList(path).getJSONArray("entries").toString()
        override fun fileDelete(path: String): Boolean =
            DeviceBridge.fileDelete(path, true).optBoolean("deleted")
    }

    internal fun launchApp(pkg: String): Boolean {
        val intent = appContext.packageManager.getLaunchIntentForPackage(pkg)
            ?: throw IllegalArgumentException("应用未安装或无启动入口: $pkg")
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        appContext.startActivity(intent)
        return true
    }

    internal fun parseButtons(arr: JSONArray?): ArrayList<Pair<String, String>> {
        val out = ArrayList<Pair<String, String>>()
        if (arr == null) return out
        for (i in 0 until arr.length()) {
            val o = arr.optJSONObject(i) ?: continue
            out.add(o.optString("id", "b$i") to o.optString("text", "确定"))
        }
        return out
    }

    internal fun showFloatWithButtons(title: String, text: String, buttonsJson: String,
                                      x: Int = 36, y: Int = 240, hideOnClick: Boolean = true): Boolean {
        val buttons = parseButtons(JSONArray(buttonsJson))
        return OverlayManager.show(appContext, title, text, x, y, buttons, hideOnClick)
    }

    fun start(context: Context, onStatus: ((String) -> Unit)? = null) {
        if (started) return
        started = true
        appContext = context.applicationContext
        listener = onStatus
        connect()
    }

    fun setListener(onStatus: (String) -> Unit) {
        listener = onStatus
    }

    private fun setStatus(text: String) {
        statusText = text
        val l = listener ?: return
        Handler(Looper.getMainLooper()).post { l(text) }
    }

    private fun deviceId(): String {
        val aid = Settings.Secure.getString(appContext.contentResolver, Settings.Secure.ANDROID_ID)
        return if (!aid.isNullOrBlank()) aid else "android-${Build.MODEL}"
    }

    private fun screenSize(): Pair<Int, Int> {
        val inst = AccessibilityAgent.awaitInstance()
        if (inst != null) return inst.screenSize()
        val dm = appContext.resources.displayMetrics
        return dm.widthPixels to dm.heightPixels
    }

    private fun connect() {
        reconnecting = false
        // OkHttp 的 HttpUrl 只接受 http/https，WebSocket 的 ws/wss 需先换成 http/https 再升级
        val httpUrl = BuildConfig.PHONECTL_WS_URL
            .replaceFirst(Regex("^ws://"), "http://")
            .replaceFirst(Regex("^wss://"), "https://")
            .toHttpUrlOrNull()
        if (httpUrl == null) {
            setStatus("WS URL 非法: ${BuildConfig.PHONECTL_WS_URL}")
            return
        }
        val url = httpUrl.newBuilder().addQueryParameter("token", BuildConfig.PHONECTL_TOKEN).build()
        val request = Request.Builder().url(url).build()
        setStatus("连接中… $httpUrl")
        ws = client.newWebSocket(request, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                webSocket.send(helloJson().toString())
                setStatus("已连接，等待 hello_ack")
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                handleMessage(webSocket, text)
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                if (ws === webSocket) ws = null
                android.util.Log.w("PhonectlAgent", "ws failure", t)
                setStatus("断开: ${t.message ?: t.javaClass.simpleName}")
                failPendingReverse()
                scheduleReconnect()
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                if (ws === webSocket) ws = null
                setStatus("连接关闭($code) $reason")
                failPendingReverse()
                scheduleReconnect()
            }
        })
    }

    private fun scheduleReconnect() {
        if (!started || reconnecting) return
        reconnecting = true
        Handler(Looper.getMainLooper()).postDelayed({
            if (started) connect()
        }, 3000)
    }

    private fun deviceJson(): JSONObject {
        val (w, h) = screenSize()
        return JSONObject()
            .put("id", deviceId())
            .put("platform", "android")
            .put("name", "${Build.BRAND} ${Build.MODEL}")
            .put("model", Build.MODEL)
            .put("brand", Build.BRAND)
            .put("os_version", Build.VERSION.RELEASE)
            .put("width", w)
            .put("height", h)
            .put("modes", JSONArray().put("accessibility"))
            .put("capabilities", JSONArray().put("node").put("stream").put("ui").put("js"))
    }

    private fun helloJson(): JSONObject = JSONObject()
        .put("type", "hello")
        .put("agent_id", "android-${deviceId()}")
        .put("name", "${Build.BRAND} ${Build.MODEL}")
        .put("version", VERSION)
        .put("devices", JSONArray().put(deviceJson()))
        .put("capabilities", JSONArray().put("stream.h264").put("js.rhino"))
        .put("js_runtime", "rhino")
        .put("meta", JSONObject().put("app_version", VERSION))

    private fun sendResult(webSocket: WebSocket, id: String, data: Any) {
        val msg = JSONObject().put("type", "result").put("id", id).put("ok", true).put("data", data)
        webSocket.send(msg.toString())
    }

    private fun sendError(webSocket: WebSocket, id: String, code: String, message: String) {
        val err = JSONObject().put("code", code).put("message", message)
        val msg = JSONObject().put("type", "result").put("id", id).put("ok", false).put("error", err)
        webSocket.send(msg.toString())
    }

    internal fun nodeToJson(n: NodeRec): JSONObject = JSONObject()
        .put("type", n.type)
        .put("label", n.label)
        .put("name", n.name)
        .put("value", n.value)
        .put("rect", JSONArray(n.rect))
        .put("clickable", n.clickable)
        .put("enabled", n.enabled)
        .put("visible", n.visible)

    private fun jsonToMap(sel: JSONObject): Map<String, Any?> {
        val out = HashMap<String, Any?>()
        val keys = sel.keys()
        while (keys.hasNext()) {
            val k = keys.next()
            out[k] = sel.opt(k)
        }
        return out
    }

    private fun selectorMap(params: JSONObject): Map<String, Any?> =
        jsonToMap(params.optJSONObject("selector") ?: JSONObject())

    /** 轮询直到命中选择器或超时；timeoutMs<=0 时只查一次。 */
    internal fun findOne(selector: JSONObject, timeoutMs: Long): NodeRec? {
        val inst = AccessibilityAgent.awaitInstance() ?: throw SecurityException("无障碍服务未开启")
        val parsed = NodeSelector.parse(jsonToMap(selector))
        val deadline = System.currentTimeMillis() + timeoutMs.coerceAtLeast(0L)
        while (true) {
            val hit = parsed.first(inst.snapshot().nodes)
            if (hit != null || System.currentTimeMillis() >= deadline) return hit
            Thread.sleep(150)
        }
    }

    /** 按文字找节点：精确优先，其次包含；轮询到超时。 */
    internal fun findTextNode(text: String, timeoutMs: Long): NodeRec? {
        val inst = AccessibilityAgent.awaitInstance() ?: throw SecurityException("无障碍服务未开启")
        val exact = NodeSelector(text = text)
        val contains = NodeSelector(textContains = text)
        val deadline = System.currentTimeMillis() + timeoutMs.coerceAtLeast(0L)
        while (true) {
            val nodes = inst.snapshot().nodes
            val hit = exact.first(nodes) ?: contains.first(nodes)
            if (hit != null || System.currentTimeMillis() >= deadline) return hit
            Thread.sleep(150)
        }
    }

    // ---- 图色 / 多点找色（设备端 Bitmap 扫描）----
    private fun parseRoi(arr: JSONArray?): IntArray? {
        if (arr == null || arr.length() < 4) return null
        return intArrayOf(arr.optInt(0), arr.optInt(1), arr.optInt(2), arr.optInt(3))
    }

    private fun screenPixels(): Triple<IntArray, Int, Int> {
        val inst = AccessibilityAgent.awaitInstance() ?: throw SecurityException("无障碍服务未开启")
        val bmp = inst.grabBitmap() ?: throw IllegalStateException("截图失败（系统限制或权限不足）")
        val w = bmp.width
        val h = bmp.height
        val pixels = IntArray(w * h)
        bmp.getPixels(pixels, 0, w, 0, 0, w, h)
        return Triple(pixels, w, h)
    }

    private fun colorHitJson(hit: ColorHit?, w: Int, h: Int, color: Int, tookMs: Long): JSONObject {
        val out = JSONObject().put("found", hit != null).put("took_ms", tookMs)
            .put("color", ColorMatcher.formatColor(color))
        if (hit != null) {
            out.put("x", hit.x).put("y", hit.y)
                .put("nx", hit.x.toDouble() / w).put("ny", hit.y.toDouble() / h)
                .put("width", w).put("height", h)
        }
        return out
    }

    internal fun findColorResult(params: JSONObject): JSONObject {
        val color = ColorMatcher.parseColor(params.optString("color"))
            ?: throw IllegalArgumentException("非法颜色（需 #RRGGBB）: ${params.optString("color")}")
        val tolerance = params.optInt("tolerance", 12)
        val roi = parseRoi(params.optJSONArray("roi"))
        val (pixels, w, h) = screenPixels()
        val t0 = System.currentTimeMillis()
        val hit = ColorMatcher.findColor(pixels, w, h, color, tolerance, roi)
        return colorHitJson(hit, w, h, color, System.currentTimeMillis() - t0)
    }

    internal fun findMultiColorResult(params: JSONObject): JSONObject {
        val arr = params.optJSONArray("colors")
            ?: throw IllegalArgumentException("缺少 colors 数组")
        if (arr.length() == 0) throw IllegalArgumentException("colors 不能为空")
        val defTol = params.optInt("tolerance", 12)
        val points = ArrayList<MultiColorPoint>()
        for (i in 0 until arr.length()) {
            val o = arr.optJSONObject(i) ?: throw IllegalArgumentException("colors[$i] 必须是对象")
            val c = ColorMatcher.parseColor(o.optString("color"))
                ?: throw IllegalArgumentException("colors[$i].color 非法: ${o.optString("color")}")
            val dx = o.optInt("dx", o.optInt("x", 0))
            val dy = o.optInt("dy", o.optInt("y", 0))
            val tol = if (o.has("tolerance")) o.optInt("tolerance") else -1
            points.add(MultiColorPoint(dx, dy, c, tol))
        }
        val roi = parseRoi(params.optJSONArray("roi"))
        val (pixels, w, h) = screenPixels()
        val t0 = System.currentTimeMillis()
        val hit = ColorMatcher.findMultiColor(pixels, w, h, points, defTol, roi)
        return colorHitJson(hit, w, h, points.first().color, System.currentTimeMillis() - t0)
            .put("points", points.size)
    }

    // ---- 控制面视觉桥（反向 RPC）：OCR / 找图 ----
    private fun bitmapBase64(bmp: android.graphics.Bitmap, jpeg: Boolean = true, quality: Int = 80): String {
        val out = java.io.ByteArrayOutputStream()
        if (jpeg) bmp.compress(android.graphics.Bitmap.CompressFormat.JPEG, quality.coerceIn(10, 100), out)
        else bmp.compress(android.graphics.Bitmap.CompressFormat.PNG, 100, out)
        return android.util.Base64.encodeToString(out.toByteArray(), android.util.Base64.NO_WRAP)
    }

    internal fun ocrResult(params: JSONObject): JSONObject {
        val inst = AccessibilityAgent.awaitInstance() ?: throw SecurityException("无障碍服务未开启")
        val bmp = inst.grabBitmap() ?: throw IllegalStateException("截图失败（系统限制或权限不足）")
        val req = JSONObject().put("image_b64", bitmapBase64(bmp, true, 85)).put("format", "jpeg")
        val lang = params.optString("lang", params.optString("languages", ""))
        if (lang.isNotBlank()) req.put("languages", lang)
        val resp = callServer("vision.ocr", req, params.optLong("timeout_ms", 25000))
            ?: throw IllegalStateException("控制面 OCR 无响应（需 phonectl serve 在线）")
        if (!resp.optBoolean("ok")) {
            val err = resp.optJSONObject("error")
            throw IllegalStateException("OCR 失败: ${err?.optString("message") ?: resp.toString()}")
        }
        return resp.optJSONObject("data") ?: JSONObject()
    }

    internal fun findImageResult(params: JSONObject): JSONObject {
        val tpl = params.optString("template_b64")
        if (tpl.isBlank()) throw IllegalArgumentException("缺少 template_b64")
        val inst = AccessibilityAgent.awaitInstance() ?: throw SecurityException("无障碍服务未开启")
        val bmp = inst.grabBitmap() ?: throw IllegalStateException("截图失败（系统限制或权限不足）")
        val req = JSONObject()
            .put("screen_b64", bitmapBase64(bmp, true, 85))
            .put("template_b64", tpl)
            .put("threshold", params.optDouble("threshold", 0.8))
        val roi = params.optJSONArray("roi")
        if (roi != null) req.put("roi", roi)
        val resp = callServer("vision.findImage", req, params.optLong("timeout_ms", 25000))
            ?: throw IllegalStateException("控制面找图无响应（需 phonectl serve 在线）")
        if (!resp.optBoolean("ok")) {
            val err = resp.optJSONObject("error")
            throw IllegalStateException("找图失败: ${err?.optString("message") ?: resp.toString()}")
        }
        return resp.optJSONObject("data") ?: JSONObject()
    }

    private fun findNodes(params: JSONObject): List<NodeRec> {
        val inst = AccessibilityAgent.awaitInstance() ?: throw SecurityException("无障碍服务未开启")
        val selector = NodeSelector.parse(selectorMap(params))
        return selector.find(inst.snapshot().nodes)
    }

    private fun snapshotJson(): JSONObject {
        val snap = (AccessibilityAgent.awaitInstance() ?: throw IllegalStateException("无障碍服务未开启"))
            .snapshot()
        val arr = JSONArray()
        for (n in snap.nodes) {
            arr.put(nodeToJson(n))
        }
        return JSONObject()
            .put("width", snap.width)
            .put("height", snap.height)
            .put("screen_text", snap.screenText)
            .put("nodes", arr)
    }

    private fun handleMessage(webSocket: WebSocket, text: String) {
        try {
            val msg = JSONObject(text)
            when (msg.optString("type")) {
                "ping" -> webSocket.send(JSONObject().put("type", "pong").toString())
                "hello_ack" -> setStatus("已注册 agent_id=${msg.optString("agent_id")}，设备=${deviceId()}")
                "result" -> resolveReverse(msg)
                // 不在 OkHttp 回调线程里直接处理 call：vision.ocr/findImage 需要反向调用控制面，
                // 阻塞等待 result 会饿死同一回调线程（死锁到超时）→ 每个 RPC 用独立线程处理
                "call" -> Thread({ handleCall(webSocket, msg) }, "phonectl-rpc").start()
            }
        } catch (e: Exception) {
            android.util.Log.e("PhonectlAgent", "handleMessage error", e)
        }
    }

    private fun handleCall(webSocket: WebSocket, msg: JSONObject) {
        val id = msg.optString("id")
        val method = msg.optString("method")
        val params = msg.optJSONObject("params") ?: JSONObject()
        try {
            val data: Any = when (method) {
                "device.info" -> deviceJson()
                "device.screen_size" -> {
                    val (w, h) = screenSize()
                    JSONObject().put("width", w).put("height", h)
                }
                "device.observe" -> snapshotJson()
                "device.repair" -> JSONObject().put("ok", AccessibilityAgent.instance != null)
                "ime.status" -> {
                    val ime = ImeService.instance
                    JSONObject()
                        .put("service_alive", ime != null)
                        .put("has_connection", ime?.hasConnection() ?: false)
                        .put("selected", Settings.Secure.getString(
                            appContext.contentResolver, Settings.Secure.DEFAULT_INPUT_METHOD) ?: "")
                }
                "ime.commit" -> {
                    val ime = ImeService.instance
                        ?: throw IllegalStateException("自定义输入法未启用/未选中")
                    val ok = ime.commitText(params.getString("text"))
                    if (!ok) throw IllegalStateException("当前无输入焦点（InputConnection 为空）")
                    JSONObject().put("ok", true)
                }
                "vision.findColor" -> findColorResult(params)
                "vision.findMultiColor" -> findMultiColorResult(params)
                "vision.ocr" -> ocrResult(params)
                "vision.findImage" -> findImageResult(params)
                "ui.float.show" -> {
                    if (!OverlayManager.hasPermission(appContext)) {
                        throw SecurityException("未授予悬浮窗权限（SYSTEM_ALERT_WINDOW）")
                    }
                    val buttons = parseButtons(params.optJSONArray("buttons"))
                    val ok = OverlayManager.show(
                        appContext,
                        params.optString("title", "phone-ctl"),
                        params.optString("text", ""),
                        params.optInt("x", 36),
                        params.optInt("y", 240),
                        buttons,
                        params.optBoolean("hide_on_click", false),
                    )
                    if (!ok) throw IllegalStateException("悬浮窗显示失败")
                    JSONObject().put("ok", true).put("showing", OverlayManager.showing)
                        .put("buttons", buttons.size)
                }
                "ui.float.update" -> {
                    val ok = OverlayManager.update(params.getString("text"))
                    JSONObject().put("ok", ok).put("showing", OverlayManager.showing)
                }
                "ui.float.html" -> {
                    if (!OverlayManager.hasPermission(appContext)) {
                        throw SecurityException("未授予悬浮窗权限（SYSTEM_ALERT_WINDOW）")
                    }
                    val html = params.getString("html")
                    val ok = OverlayManager.showHtml(
                        appContext,
                        params.optString("title", "phone-ctl"),
                        html,
                        params.optInt("width", 720),
                        params.optInt("height", 480),
                        params.optInt("x", 80),
                        params.optInt("y", 400),
                        params.optBoolean("focusable", false),
                    )
                    if (!ok) throw IllegalStateException("HTML 悬浮窗显示失败")
                    JSONObject().put("ok", true).put("showing", OverlayManager.showing).put("mode", "html")
                }
                "ui.float.hide" -> {
                    val was = OverlayManager.showing
                    OverlayManager.hide()
                    JSONObject().put("ok", true).put("was_showing", was).put("showing", OverlayManager.showing)
                }
                "ui.toast" -> {
                    OverlayManager.toast(appContext, params.getString("text"))
                    JSONObject().put("ok", true)
                }
                "device.screenshot" -> {
                    val inst = AccessibilityAgent.awaitInstance()
                        ?: throw SecurityException("无障碍服务未开启")
                    val fmt = params.optString("format", "jpeg").lowercase()
                    val quality = params.optInt("quality", 80)
                    val shot = inst.captureScreenshot(fmt == "png", quality)
                        ?: throw IllegalStateException("无障碍截图失败（需 Android 11+ 且开启截图能力）")
                    JSONObject()
                        .put("format", if (fmt == "png") "png" else "jpeg")
                        .put("width", shot.second)
                        .put("height", shot.third)
                        .put("data_b64", android.util.Base64.encodeToString(shot.first, android.util.Base64.NO_WRAP))
                }
                "node.find" -> {
                    val found = findNodes(params)
                    JSONObject().put("found", found.isNotEmpty())
                        .put("node", if (found.isNotEmpty()) nodeToJson(found.first()) else JSONObject.NULL)
                        .put("nodes", JSONArray().apply { found.forEach { put(nodeToJson(it)) } })
                        .put("confidence", 1.0)
                }
                "node.exists" -> {
                    val found = findNodes(params)
                    JSONObject().put("exists", found.isNotEmpty())
                }
                "node.wait" -> {
                    val timeout = params.optLong("timeout_ms", 5000).coerceIn(100, 15000)
                    val deadline = System.currentTimeMillis() + timeout
                    var found = findNodes(params)
                    while (found.isEmpty() && System.currentTimeMillis() < deadline) {
                        Thread.sleep(200)
                        found = findNodes(params)
                    }
                    JSONObject().put("found", found.isNotEmpty())
                        .put("node", if (found.isNotEmpty()) nodeToJson(found.first()) else JSONObject.NULL)
                        .put("confidence", if (found.isNotEmpty()) 1.0 else 0.0)
                }
                "node.click" -> {
                    val found = findNodes(params)
                    if (found.isEmpty()) {
                        JSONObject().put("ok", false).put("found", false)
                    } else {
                        val inst = AccessibilityAgent.awaitInstance()
                            ?: throw SecurityException("无障碍服务未开启")
                        val rect = found.first().rect
                        val (w, h) = inst.screenSize()
                        val cx = (rect[0] + rect[2] / 2.0) / w
                        val cy = (rect[1] + rect[3] / 2.0) / h
                        val ok = inst.tapNorm(cx, cy, true)
                        JSONObject().put("ok", ok).put("found", true)
                            .put("x", cx).put("y", cy)
                    }
                }
                "ui.tap" -> {
                    val inst = AccessibilityAgent.awaitInstance()
                        ?: throw SecurityException("无障碍服务未开启")
                    val ok = inst.tapNorm(params.getDouble("x"), params.getDouble("y"),
                        params.optBoolean("norm", true))
                    if (!ok) throw IllegalStateException("手势未执行")
                    JSONObject().put("ok", true)
                }
                "ui.swipe" -> {
                    val inst = AccessibilityAgent.awaitInstance()
                        ?: throw SecurityException("无障碍服务未开启")
                    val ok = inst.swipeNorm(
                        params.getDouble("x1"), params.getDouble("y1"),
                        params.getDouble("x2"), params.getDouble("y2"),
                        params.optInt("duration_ms", 300), params.optBoolean("norm", true)
                    )
                    if (!ok) throw IllegalStateException("滑动手势未执行")
                    JSONObject().put("ok", true)
                }
                "ui.text" -> {
                    val inst = AccessibilityAgent.awaitInstance()
                        ?: throw SecurityException("无障碍服务未开启")
                    val ok = inst.typeText(params.getString("text"))
                    if (!ok) throw IllegalStateException("当前无聚焦输入框")
                    JSONObject().put("ok", true)
                }
                "ui.press" -> {
                    val inst = AccessibilityAgent.awaitInstance()
                        ?: throw SecurityException("无障碍服务未开启")
                    val ok = inst.pressKey(params.getString("key"))
                    if (!ok) throw IllegalArgumentException("不支持的按键: ${params.optString("key")}")
                    JSONObject().put("ok", true)
                }
                "app.launch" -> {
                    val pkg = params.getString("bundle")
                    val intent = appContext.packageManager.getLaunchIntentForPackage(pkg)
                        ?: throw IllegalArgumentException("应用未安装或无启动入口: $pkg")
                    intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                    appContext.startActivity(intent)
                    JSONObject().put("ok", true)
                }
                "app.openUrl" -> JSONObject().put("ok", DeviceBridge.openUrl(params.getString("url")))
                "clipboard.set" -> JSONObject().put("ok", DeviceBridge.setClipboard(params.getString("text")))
                "clipboard.get" -> JSONObject().put("ok", true).put("text", DeviceBridge.getClipboard())
                "gallery.push" -> DeviceBridge.pushGallery(
                    params.optString("filename", ""),
                    params.optString("mime", "image/png"),
                    params.getString("data_b64"),
                )
                "file.list" -> DeviceBridge.fileList(params.optString("path", ""))
                "file.push" -> DeviceBridge.filePush(params.getString("path"), params.getString("data_b64"))
                "file.pull" -> DeviceBridge.filePull(params.getString("path"))
                "file.delete" -> DeviceBridge.fileDelete(params.getString("path"), params.optBoolean("recursive", false))
                "js.eval" -> {
                    val result = js.eval(params.getString("source"), params.optLong("timeout_ms", 3000))
                    JSONObject().put("ok", true).put("result", JSONObject.wrap(result))
                }
                "script.load" -> {
                    val sid = params.getString("script_id")
                    val p = params.opt("params")
                    val paramsJson = if (p == null || p == JSONObject.NULL) null else p.toString()
                    ScriptManager.load(sid, params.getString("source"), paramsJson,
                        params.optLong("timeout_ms", 0L))
                    JSONObject().put("ok", true).put("script_id", sid)
                }
                "script.start" -> {
                    val p = params.opt("params")
                    val paramsJson = if (p == null || p == JSONObject.NULL) null else p.toString()
                    val started = ScriptManager.start(params.getString("script_id"), paramsJson) { ev, payload ->
                        emitEvent(ev, payload)
                    }
                    started
                }
                "script.stop" -> ScriptManager.stop(params.getString("script_id"))
                "script.status" -> ScriptManager.status(params.getString("script_id"))
                "script.list" -> JSONObject().put("scripts", ScriptManager.list())
                else -> throw UnsupportedOperationException("不支持的方法: $method")
            }
            sendResult(webSocket, id, data)
        } catch (e: SecurityException) {
            sendError(webSocket, id, "permission_denied", e.message ?: "permission denied")
        } catch (e: UnsupportedOperationException) {
            sendError(webSocket, id, "unsupported", e.message ?: "unsupported")
        } catch (e: IllegalArgumentException) {
            sendError(webSocket, id, "bad_request", e.message ?: "bad request")
        } catch (e: Exception) {
            sendError(webSocket, id, "internal", "${e.javaClass.simpleName}: ${e.message}")
        }
    }
}
