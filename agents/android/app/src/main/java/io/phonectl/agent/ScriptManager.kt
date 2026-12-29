package io.phonectl.agent

import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.atomic.AtomicBoolean

/**
 * JS 脚本生命周期管理（M15）：script.load / script.start / script.stop / script.status / script.list。
 * - 每个脚本在独立线程执行；stop 通过 Rhino 指令回调中断（只能中断纯 JS 循环，阻塞在 JNI/Thread.sleep 需等返回）
 * - 日志走 Agent event:log；开始/结束推 event:script.started / script.exit（含 status/result/error/duration_ms）
 * - 脚本可通过全局 `params` 读取 JSON 参数，通过 `device.log/tap/swipe` 访问设备
 */
object ScriptManager {
    private class Def(val source: String, val paramsJson: String?, val timeoutMs: Long)
    private class Run(val id: String, val cancel: AtomicBoolean) {
        var thread: Thread = Thread.currentThread()
        @Volatile var status: String = "running"
        @Volatile var result: Any? = null
        @Volatile var error: String? = null
        @Volatile var startedAt: Long = 0L
        @Volatile var finishedAt: Long = 0L
        @Volatile var durationMs: Long = 0L
    }

    private val lock = Any()
    private val defs = HashMap<String, Def>()
    private val runs = HashMap<String, Run>()

    fun load(id: String, source: String, paramsJson: String?, timeoutMs: Long) {
        // 支持控制面加密下发（PCE1: AES-GCM）；明文脚本原样执行
        val plain = ScriptCrypto.decrypt(source, BuildConfig.PHONECTL_SCRIPT_KEY)
        synchronized(lock) {
            defs[id] = Def(plain, paramsJson, timeoutMs.coerceAtLeast(0L))
        }
    }

    fun start(id: String, paramsOverride: String?, onEvent: (String, JSONObject) -> Unit): JSONObject {
        val def = synchronized(lock) { defs[id] }
            ?: throw IllegalArgumentException("脚本未加载: $id")
        synchronized(lock) {
            if (runs[id]?.thread?.isAlive == true) throw IllegalStateException("脚本已在运行: $id")
        }
        val cancel = AtomicBoolean(false)
        val paramsJson = paramsOverride ?: def.paramsJson
        val run = Run(id, cancel)
        val thread = Thread({
            val started = System.currentTimeMillis()
            run.startedAt = started
            var status = "finished"
            var result: Any? = null
            var error: String? = null
            try {
                onEvent("script.started", JSONObject().put("script_id", id))
                result = JsRuntime(AgentRuntime.AgentJsHost(id)).eval(
                    def.source, timeoutMs = def.timeoutMs, paramsJson = paramsJson, cancel = cancel
                )
            } catch (e: Throwable) {
                if (cancel.get() || e is JsTimeoutException && e.message == "JavaScript 已停止") {
                    status = "stopped"
                } else {
                    status = "error"
                    error = "${e.javaClass.simpleName}: ${e.message}"
                }
            }
            if (cancel.get()) status = "stopped"
            val finished = System.currentTimeMillis()
            run.status = status
            run.result = result
            run.error = error
            run.finishedAt = finished
            run.durationMs = finished - started
            try {
                onEvent("script.exit", JSONObject()
                    .put("script_id", id)
                    .put("status", status)
                    .put("result", JSONObject.wrap(result))
                    .put("error", error ?: JSONObject.NULL)
                    .put("duration_ms", run.durationMs))
            } catch (_: Exception) {
            }
        }, "phonectl-script-$id")
        run.thread = thread
        synchronized(lock) { runs[id] = run }
        thread.start()
        return JSONObject().put("ok", true).put("script_id", id).put("state", "running")
    }

    fun stop(id: String): JSONObject {
        val run = synchronized(lock) { runs[id] }
            ?: return JSONObject().put("ok", true).put("script_id", id).put("was_running", false)
        val wasRunning = run.thread.isAlive
        run.cancel.set(true)
        return JSONObject().put("ok", true).put("script_id", id).put("was_running", wasRunning)
    }

    fun status(id: String): JSONObject {
        val def = synchronized(lock) { defs[id] }
        val run = synchronized(lock) { runs[id] }
        val out = JSONObject().put("script_id", id).put("loaded", def != null)
        if (run == null) {
            return out.put("state", if (def != null) "idle" else "unknown").put("running", false)
        }
        val alive = run.thread.isAlive
        out.put("state", if (alive) "running" else run.status)
            .put("running", alive)
            .put("result", JSONObject.wrap(run.result))
            .put("error", run.error ?: JSONObject.NULL)
            .put("duration_ms", run.durationMs)
        return out
    }

    fun list(): JSONArray {
        val ids = synchronized(lock) { defs.keys.toList() }
        val arr = JSONArray()
        for (id in ids) arr.put(status(id))
        return arr
    }
}
