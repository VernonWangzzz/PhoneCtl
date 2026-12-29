package io.phonectl.agent

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test

class JsRuntimeTest {
    private class FakeHost : JsHost {
        val taps = ArrayList<Pair<Double, Double>>()
        val logs = ArrayList<String>()
        val clickedTexts = ArrayList<String>()
        var texts = ArrayList<String>()
        override fun tap(x: Double, y: Double): Boolean {
            taps.add(x to y)
            return true
        }

        override fun longTap(x: Double, y: Double, durationMs: Double): Boolean = true
        override fun swipe(x1: Double, y1: Double, x2: Double, y2: Double): Boolean = true
        override fun log(line: String) {
            logs.add(line)
        }

        override fun screenText(): String = "screen text"
        override fun findNode(selectorJson: String, timeoutMs: Double): String =
            if (selectorJson.contains("OK")) "{\"label\":\"OK\",\"rect\":[0,0,10,10]}" else ""
        override fun clickNode(selectorJson: String, timeoutMs: Double): Boolean = true
        override fun clickText(text: String, timeoutMs: Double): Boolean {
            clickedTexts.add(text)
            return true
        }

        override fun waitText(text: String, timeoutMs: Double): Boolean = true
        override fun text(value: String): Boolean {
            texts.add(value)
            return true
        }

        override fun press(key: String): Boolean = true
        override fun launch(pkg: String): Boolean = true
        override fun sleep(ms: Double): Boolean = true
        override fun currentPackage(): String = "com.test"
        override fun findColor(color: String, tolerance: Double, roiJson: String): String =
            "{\"found\":true,\"x\":10,\"y\":20,\"nx\":0.1,\"ny\":0.2}"
        override fun findMultiColor(colorsJson: String, tolerance: Double, roiJson: String): String =
            "{\"found\":true,\"x\":30,\"y\":40,\"nx\":0.3,\"ny\":0.4}"
        override fun floatShow(title: String, text: String): Boolean = true
        override fun floatShowButtons(title: String, text: String, buttonsJson: String): Boolean = true
        override fun floatShowHtml(title: String, html: String, width: Double, height: Double): Boolean = true
        override fun floatUpdate(text: String): Boolean = true
        override fun floatHide(): Boolean = true
        override fun toast(text: String): Boolean = true
        override fun ocr(lang: String): String =
            "{\"blocks\":[{\"text\":\"设置\",\"confidence\":0.99,\"bbox\":{\"x\":0.1,\"y\":0.2,\"w\":0.3,\"h\":0.1}}],\"count\":1}"
        override fun findImage(templateB64: String, threshold: Double, roiJson: String): String =
            "{\"found\":true,\"score\":1.0,\"x\":100,\"y\":200,\"w\":20,\"h\":10,\"nx\":0.5,\"ny\":0.6}"
        var clip = ""
        var openedUrl = ""
        var pushedGallery = ""
        override fun setClipboard(text: String): Boolean {
            clip = text
            return true
        }
        override fun getClipboard(): String = clip
        override fun openUrl(url: String): Boolean {
            openedUrl = url
            return true
        }
        override fun pushGallery(filename: String, mime: String, dataB64: String): Boolean {
            pushedGallery = filename + "|" + mime + "|" + dataB64
            return true
        }
        val files = HashMap<String, String>()
        override fun filePush(path: String, dataB64: String): Boolean {
            files[path] = dataB64
            return true
        }
        override fun filePull(path: String): String = files[path] ?: ""
        override fun fileList(path: String): String =
            "[{\"name\":\"a.txt\",\"path\":\"a.txt\",\"is_dir\":false,\"size\":3}]"
        override fun fileDelete(path: String): Boolean = files.remove(path) != null
    }

    @Test
    fun evaluatesArithmeticAndJson() {
        val rt = JsRuntime()
        assertEquals(3.0, rt.eval("1 + 2") as Double, 0.0001)
        assertEquals("{\"a\":1}", rt.eval("JSON.stringify({a:1})") as String)
    }

    @Test
    fun exposesJavaHostToJavaScript() {
        val host = FakeHost()
        val rt = JsRuntime(host)
        val out = rt.eval("device.log('from-js'); device.tap(0.25, 0.75); 'done'")
        assertEquals("done", out)
        assertEquals(listOf("from-js"), host.logs)
        assertEquals(listOf(0.25 to 0.75), host.taps)
    }

    @Test
    fun abortsInfiniteLoopOnTimeout() {
        val rt = JsRuntime()
        val start = System.currentTimeMillis()
        try {
            rt.eval("while (true) {}", timeoutMs = 150)
            fail("expected timeout")
        } catch (e: JsTimeoutException) {
            assertTrue(System.currentTimeMillis() - start < 2000)
        }
    }

    @Test
    fun bindsParamsJsonAsGlobalObject() {
        val rt = JsRuntime()
        val out = rt.eval("params.a + params.b", paramsJson = "{\"a\":2,\"b\":3}")
        assertEquals(5.0, out as Double, 0.0001)
    }

    @Test
    fun cancelFlagStopsScript() {
        val rt = JsRuntime()
        val cancel = java.util.concurrent.atomic.AtomicBoolean(false)
        val setter = Thread {
            Thread.sleep(120)
            cancel.set(true)
        }
        setter.start()
        val start = System.currentTimeMillis()
        try {
            rt.eval("while (true) {}", timeoutMs = 5000, cancel = cancel)
            fail("expected stop")
        } catch (e: JsTimeoutException) {
            assertEquals("JavaScript 已停止", e.message)
            assertTrue(System.currentTimeMillis() - start < 2000)
        }
        setter.join()
    }

    @Test
    fun preludeHelpersBridgeToHost() {
        val host = FakeHost()
        val rt = JsRuntime(host)
        val out = rt.eval(
            "var n = find({text: 'OK'}); console.log(n.label); clickText('关于手机'); text('hi'); screenText();",
            timeoutMs = 3000
        )
        assertEquals("screen text", out)
        assertEquals(listOf("OK"), host.logs)
        assertEquals(listOf("关于手机"), host.clickedTexts)
        assertEquals(listOf("hi"), host.texts)
    }

    @Test
    fun findColorHelpersBridgeToHost() {
        val host = FakeHost()
        val rt = JsRuntime(host)
        val out = rt.eval(
            "var c = findColor('#112233', 8); var m = findMultiColor([{dx:0,dy:0,color:'#112233'},{dx:2,dy:0,color:'#445566'}]); [c.x, c.y, m.x, m.y];",
            timeoutMs = 3000
        )
        @Suppress("UNCHECKED_CAST")
        val arr = out as List<Any>
        assertEquals(10.0, (arr[0] as Number).toDouble(), 0.0001)
        assertEquals(20.0, (arr[1] as Number).toDouble(), 0.0001)
        assertEquals(30.0, (arr[2] as Number).toDouble(), 0.0001)
        assertEquals(40.0, (arr[3] as Number).toDouble(), 0.0001)
    }

    @Test
    fun ocrAndFindImageHelpersBridgeToHost() {
        val host = FakeHost()
        val rt = JsRuntime(host)
        val out = rt.eval(
            "var b = ocr(); var t = ocrText(); var h = findImage('QUJD', 0.9); [b.length, b[0].text, t, h.x, h.score];",
            timeoutMs = 3000
        )
        @Suppress("UNCHECKED_CAST")
        val arr = out as List<Any>
        assertEquals(1.0, (arr[0] as Number).toDouble(), 0.0001)
        assertEquals("设置", arr[1] as String)
        assertEquals("设置", arr[2] as String)
        assertEquals(100.0, (arr[3] as Number).toDouble(), 0.0001)
        assertEquals(1.0, (arr[4] as Number).toDouble(), 0.0001)
    }

    @Test
    fun bridgeHelpersClipboardUrlGallery() {
        val host = FakeHost()
        val rt = JsRuntime(host)
        val out = rt.eval(
            "setClipboard('hello-clip'); openUrl('https://example.com'); pushGallery('a.png','image/png','QUJD'); [getClipboard(), true, true];",
            timeoutMs = 3000
        )
        @Suppress("UNCHECKED_CAST")
        val arr = out as List<Any>
        assertEquals("hello-clip", arr[0] as String)
        assertEquals("hello-clip", host.clip)
        assertEquals("https://example.com", host.openedUrl)
        assertEquals("a.png|image/png|QUJD", host.pushedGallery)
    }

    @Test
    fun fileHelpersBridgeToHost() {
        val host = FakeHost()
        val rt = JsRuntime(host)
        val out = rt.eval(
            "var ok = filePush('dir/a.txt','QUJD'); var p = filePull('dir/a.txt'); var l = fileList('dir'); var d = fileDelete('dir/a.txt'); [ok, p, l.length, l[0].name, d, filePull('dir/a.txt')];",
            timeoutMs = 3000
        )
        @Suppress("UNCHECKED_CAST")
        val arr = out as List<Any>
        assertEquals(true, arr[0])
        assertEquals("QUJD", arr[1] as String)
        assertEquals(1.0, (arr[2] as Number).toDouble(), 0.0001)
        assertEquals("a.txt", arr[3] as String)
        assertEquals(true, arr[4])
        assertEquals("", arr[5] as String)
    }
}
