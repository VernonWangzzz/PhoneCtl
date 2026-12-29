package io.phonectl.agent

import org.mozilla.javascript.Context
import org.mozilla.javascript.ContextFactory
import org.mozilla.javascript.Scriptable
import org.mozilla.javascript.ScriptableObject

/** JS 脚本可访问的设备对象（Rhino 直通 JVM 方法）：手势/节点查找/点击/文本/按键/启动 App/日志。 */
interface JsHost {
    fun tap(x: Double, y: Double): Boolean
    fun longTap(x: Double, y: Double, durationMs: Double): Boolean
    fun swipe(x1: Double, y1: Double, x2: Double, y2: Double): Boolean
    fun log(line: String)
    fun screenText(): String
    fun findNode(selectorJson: String, timeoutMs: Double): String
    fun clickNode(selectorJson: String, timeoutMs: Double): Boolean
    fun clickText(text: String, timeoutMs: Double): Boolean
    fun waitText(text: String, timeoutMs: Double): Boolean
    fun text(value: String): Boolean
    fun press(key: String): Boolean
    fun launch(pkg: String): Boolean
    fun sleep(ms: Double): Boolean
    fun currentPackage(): String
    fun findColor(color: String, tolerance: Double, roiJson: String): String
    fun findMultiColor(colorsJson: String, tolerance: Double, roiJson: String): String
    fun floatShow(title: String, text: String): Boolean
    fun floatShowButtons(title: String, text: String, buttonsJson: String): Boolean
    fun floatShowHtml(title: String, html: String, width: Double, height: Double): Boolean
    fun floatUpdate(text: String): Boolean
    fun floatHide(): Boolean
    fun toast(text: String): Boolean
    fun ocr(lang: String): String
    fun findImage(templateB64: String, threshold: Double, roiJson: String): String
    fun setClipboard(text: String): Boolean
    fun getClipboard(): String
    fun openUrl(url: String): Boolean
    fun pushGallery(filename: String, mime: String, dataB64: String): Boolean
    fun filePush(path: String, dataB64: String): Boolean
    fun filePull(path: String): String
    fun fileList(path: String): String
    fun fileDelete(path: String): Boolean
}

class JsTimeoutException(message: String) : RuntimeException(message)

/**
 * 基于 Mozilla Rhino（MPL-2.0）的 JS 运行时 PoC：
 * - interpreted 模式（optimizationLevel=-1）适配 Android；
 * - instructionObserverThreshold + deadline 实现脚本超时中断（防 while(true)）；
 * - device 绑定 JsHost（后续桥接到 AccessibilityAgent/AgentRuntime）。
 */
class JsRuntime(private val host: JsHost? = null) {
    private val factory = object : ContextFactory() {
        override fun makeContext(): Context {
            val cx = super.makeContext()
            cx.optimizationLevel = -1
            return cx
        }

        override fun observeInstructionCount(cx: Context, instructionCount: Int) {
            val cancel = cx.getThreadLocal("phonectl_cancel") as? java.util.concurrent.atomic.AtomicBoolean
            if (cancel != null && cancel.get()) {
                throw JsTimeoutException("JavaScript 已停止")
            }
            val deadline = cx.getThreadLocal("phonectl_deadline") as? Long ?: return
            if (System.currentTimeMillis() > deadline) {
                throw JsTimeoutException("JavaScript 执行超时")
            }
        }
    }

    fun eval(
        source: String,
        timeoutMs: Long = 3000,
        paramsJson: String? = null,
        cancel: java.util.concurrent.atomic.AtomicBoolean? = null,
    ): Any? {
        val cx = factory.enterContext()
        try {
            cx.instructionObserverThreshold = 10000
            if (timeoutMs > 0) cx.putThreadLocal("phonectl_deadline", System.currentTimeMillis() + timeoutMs)
            if (cancel != null) cx.putThreadLocal("phonectl_cancel", cancel)
            val scope: Scriptable = cx.initStandardObjects()
            if (host != null) {
                val wrapped = Context.javaToJS(host, scope)
                ScriptableObject.putProperty(scope, "device", wrapped)
            }
            if (paramsJson != null) {
                val literal = "\"" + paramsJson
                    .replace("\\", "\\\\").replace("\"", "\\\"")
                    .replace("\n", "\\n").replace("\r", "\\r")
                    .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029") + "\""
                cx.evaluateString(scope, "var params = JSON.parse($literal);", "params.js", 1, null)
            }
            if (host != null) {
                cx.evaluateString(scope, JS_PRELUDE, "prelude.js", 1, null)
            }
            val result = cx.evaluateString(scope, source, "main.js", 1, null)
            return Context.jsToJava(result, Any::class.java)
        } finally {
            Context.exit()
        }
    }

    companion object {
        /** 脚本全局便捷函数（基于 device Java 桥）；选择器传对象即可，内部 JSON.stringify。 */
        private const val JS_PRELUDE = """
var console = { log: function(s) { device.log(String(s)); } };
function find(sel, timeoutMs) {
  var raw = device.findNode(typeof sel === 'string' ? sel : JSON.stringify(sel), timeoutMs || 0);
  return raw ? JSON.parse(raw) : null;
}
function waitFor(sel, timeoutMs) { return find(sel, timeoutMs === undefined ? 6000 : timeoutMs); }
function click(sel, timeoutMs) {
  return device.clickNode(typeof sel === 'string' ? sel : JSON.stringify(sel), timeoutMs === undefined ? 3000 : timeoutMs);
}
function clickText(t, timeoutMs) { return device.clickText(String(t), timeoutMs === undefined ? 6000 : timeoutMs); }
function waitText(t, timeoutMs) { return device.waitText(String(t), timeoutMs === undefined ? 6000 : timeoutMs); }
function longTap(x, y) { return device.longTap(x, y, 600); }
function text(s) { return device.text(String(s)); }
function press(k) { return device.press(String(k)); }
function launch(pkg) { return device.launch(String(pkg)); }
function setClipboard(s) { return device.setClipboard(String(s)); }
function getClipboard() { return device.getClipboard(); }
function openUrl(u) { return device.openUrl(String(u)); }
function pushGallery(filename, mime, b64) { return device.pushGallery(String(filename), String(mime), String(b64)); }
function filePush(path, b64) { return device.filePush(String(path), String(b64)); }
function filePull(path) { return device.filePull(String(path)); }
function fileList(path) {
  var raw = device.fileList(String(path === undefined ? "" : path));
  return raw ? JSON.parse(raw) : [];
}
function fileDelete(path) { return device.fileDelete(String(path)); }
function sleep(ms) { return device.sleep(ms); }
function screenText() { return device.screenText(); }
function currentPackage() { return device.currentPackage(); }
function findColor(color, tolerance, roi) {
  var raw = device.findColor(String(color), tolerance === undefined ? 12 : tolerance, roi ? JSON.stringify(roi) : "");
  var r = raw ? JSON.parse(raw) : null;
  return r && r.found ? r : null;
}
function findMultiColor(colors, tolerance, roi) {
  var raw = device.findMultiColor(JSON.stringify(colors), tolerance === undefined ? 12 : tolerance, roi ? JSON.stringify(roi) : "");
  var r = raw ? JSON.parse(raw) : null;
  return r && r.found ? r : null;
}
function clickColor(color, tolerance, roi) {
  var r = findColor(color, tolerance, roi);
  return r ? device.tap(r.nx, r.ny) : false;
}
function showFloat(text, title, buttons) {
  if (buttons && buttons.length) {
    return device.floatShowButtons(title === undefined ? 'phone-ctl' : String(title), String(text), JSON.stringify(buttons));
  }
  return device.floatShow(title === undefined ? 'phone-ctl' : String(title), String(text));
}
function updateFloat(text) { return device.floatUpdate(String(text)); }
function hideFloat() { return device.floatHide(); }
function toast(text) { return device.toast(String(text)); }
function showHtml(html, title, width, height) {
  return device.floatShowHtml(title === undefined ? 'phone-ctl' : String(title), String(html),
    width === undefined ? 720 : width, height === undefined ? 480 : height);
}
function ocr(lang) {
  var raw = device.ocr(lang ? String(lang) : "");
  var r = raw ? JSON.parse(raw) : null;
  return r && r.blocks ? r.blocks : [];
}
function ocrText(lang) {
  var b = ocr(lang);
  var out = [];
  for (var i = 0; i < b.length; i++) out.push(b[i].text);
  return out.join(' ');
}
function findImage(templateB64, threshold, roi) {
  var raw = device.findImage(String(templateB64), threshold === undefined ? 0.8 : threshold, roi ? JSON.stringify(roi) : "");
  var r = raw ? JSON.parse(raw) : null;
  return r && r.found ? r : null;
}
function logd(m) { console.log(String(m)); }
function logi(m) { console.log(String(m)); }
function logw(m) { console.log(String(m)); }
function loge(m) { console.log(String(m)); }
function oge(m) { console.log(String(m)); }
function back() { return press('BACK'); }
function home() { return press('HOME'); }
function launchApp(pkg) { return launch(String(pkg)); }
function getPackageName() { return currentPackage(); }
function setText(s) { return text(String(s)); }
function inputText(s) { return setText(s); }
"""
    }
}
