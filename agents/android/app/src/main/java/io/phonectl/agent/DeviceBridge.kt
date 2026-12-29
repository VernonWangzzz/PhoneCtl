package io.phonectl.agent

import android.content.ClipData
import android.content.ClipboardManager
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.provider.MediaStore
import android.util.Base64
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/** M18 中控桥接：剪贴板、URL Scheme、图片写入相册（MediaStore，无需存储权限）。 */
object DeviceBridge {
    private const val MAX_GALLERY_BYTES = 12 * 1024 * 1024

    fun setClipboard(text: String): Boolean {
        val cm = AgentRuntime.appContext.getSystemService(Context.CLIPBOARD_SERVICE) as? ClipboardManager
            ?: return false
        cm.setPrimaryClip(ClipData.newPlainText("phonectl", text))
        return true
    }

    /** Android 10+ 后台应用读取剪贴板受系统限制，可能返回空串。 */
    fun getClipboard(): String {
        val cm = AgentRuntime.appContext.getSystemService(Context.CLIPBOARD_SERVICE) as? ClipboardManager
            ?: return ""
        if (!cm.hasPrimaryClip()) return ""
        val clip = cm.primaryClip ?: return ""
        if (clip.itemCount == 0) return ""
        val item = clip.getItemAt(0)
        return item.coerceToText(AgentRuntime.appContext)?.toString() ?: ""
    }

    fun openUrl(url: String): Boolean {
        val u = url.trim()
        if (u.isEmpty()) throw IllegalArgumentException("url 为空")
        val uri = Uri.parse(u)
        if (uri.scheme.isNullOrBlank()) throw IllegalArgumentException("URL 缺少 scheme: $u")
        val intent = Intent(Intent.ACTION_VIEW, uri).apply {
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        try {
            AgentRuntime.appContext.startActivity(intent)
        } catch (e: Exception) {
            throw IllegalArgumentException("无法打开 URL: $u (${e.javaClass.simpleName})")
        }
        return true
    }

    private fun safeName(raw: String?, fallbackExt: String = ".png"): String {
        val base = (raw ?: "").trim().ifEmpty {
            "phonectl-" + SimpleDateFormat("yyyyMMdd-HHmmss", Locale.US).format(Date()) + fallbackExt
        }
        val cleaned = base.replace(Regex("[^A-Za-z0-9._-]"), "_").take(100)
        return if (cleaned.contains('.')) cleaned else cleaned + fallbackExt
    }

    fun pushGallery(filename: String?, mime: String?, dataB64: String): JSONObject {
        if (dataB64.isBlank()) throw IllegalArgumentException("data_b64 为空")
        val bytes = try {
            Base64.decode(dataB64, Base64.DEFAULT)
        } catch (e: Exception) {
            throw IllegalArgumentException("data_b64 不是合法 base64")
        }
        if (bytes.isEmpty()) throw IllegalArgumentException("图片数据为空")
        if (bytes.size > MAX_GALLERY_BYTES) throw IllegalArgumentException("图片过大（>12MB）")
        val ctx = AgentRuntime.appContext
        val name = safeName(filename, if ((mime ?: "").startsWith("video/")) ".mp4" else ".png")
        val mt = mime?.takeIf { it.isNotBlank() } ?: if (name.endsWith(".jpg", true) || name.endsWith(".jpeg", true)) "image/jpeg" else "image/png"
        val collection = MediaStore.Images.Media.EXTERNAL_CONTENT_URI
        val values = ContentValues().apply {
            put(MediaStore.MediaColumns.DISPLAY_NAME, name)
            put(MediaStore.MediaColumns.MIME_TYPE, mt)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                put(MediaStore.MediaColumns.RELATIVE_PATH, Environment.DIRECTORY_PICTURES + "/phonectl")
                put(MediaStore.MediaColumns.IS_PENDING, 1)
            }
        }
        val resolver = ctx.contentResolver
        val uri = resolver.insert(collection, values)
            ?: throw IllegalStateException("MediaStore insert 失败")
        try {
            resolver.openOutputStream(uri)?.use { it.write(bytes) }
                ?: throw IllegalStateException("无法打开相册输出流")
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                val done = ContentValues().apply { put(MediaStore.MediaColumns.IS_PENDING, 0) }
                resolver.update(uri, done, null, null)
            }
        } catch (e: Exception) {
            try { resolver.delete(uri, null, null) } catch (_: Exception) {}
            throw e
        }
        return JSONObject().put("ok", true).put("uri", uri.toString())
            .put("display_name", name).put("mime", mt).put("size", bytes.size)
    }

    // ---- 通用文件（App 专属外置目录 files/phonectl，无需存储权限） ----
    private const val MAX_FILE_BYTES = 16 * 1024 * 1024

    private fun rootDir(): File {
        val ext = AgentRuntime.appContext.getExternalFilesDir(null) ?: AgentRuntime.appContext.filesDir
        return File(ext, "phonectl").apply { mkdirs() }
    }

    private fun safeFile(rel: String?): Pair<File, String> {
        val root = rootDir().canonicalFile
        val raw = (rel ?: "").replace('\\', '/').trim().trimStart('/')
        val parts = raw.split('/').filter { it.isNotEmpty() }
        if (parts.any { it == ".." || it == "." }) throw IllegalArgumentException("路径不允许包含 . 或 ..")
        val f = if (parts.isEmpty()) root else File(root, parts.joinToString("/")).canonicalFile
        if (f != root && !f.path.startsWith(root.path + File.separator)) {
            throw IllegalArgumentException("路径越界: $rel")
        }
        val shown = if (f == root) "" else f.relativeTo(root).path.replace(File.separatorChar, '/')
        return f to shown
    }

    fun filePush(path: String, dataB64: String): JSONObject {
        if (dataB64.isBlank()) throw IllegalArgumentException("data_b64 为空")
        val bytes = try {
            Base64.decode(dataB64, Base64.DEFAULT)
        } catch (e: Exception) {
            throw IllegalArgumentException("data_b64 不是合法 base64")
        }
        if (bytes.size > MAX_FILE_BYTES) throw IllegalArgumentException("文件过大（>16MB）")
        val (f, shown) = safeFile(path)
        if (shown.isEmpty()) throw IllegalArgumentException("path 不能为空")
        if (f.isDirectory) throw IllegalArgumentException("目标是目录: $shown")
        f.parentFile?.mkdirs()
        f.writeBytes(bytes)
        return JSONObject().put("ok", true).put("path", shown).put("size", bytes.size)
            .put("dir", rootDir().canonicalPath)
    }

    fun filePull(path: String): JSONObject {
        val (f, shown) = safeFile(path)
        if (shown.isEmpty()) throw IllegalArgumentException("path 不能为空")
        if (!f.isFile) throw IllegalArgumentException("文件不存在: $shown")
        if (f.length() > MAX_FILE_BYTES) throw IllegalArgumentException("文件过大（>16MB）")
        val bytes = f.readBytes()
        return JSONObject().put("ok", true).put("path", shown).put("size", bytes.size)
            .put("data_b64", Base64.encodeToString(bytes, Base64.NO_WRAP))
    }

    fun fileList(path: String?): JSONObject {
        val (f, shown) = safeFile(path)
        if (!f.exists()) throw IllegalArgumentException("目录不存在: $shown")
        if (!f.isDirectory) throw IllegalArgumentException("不是目录: $shown")
        val children = f.listFiles() ?: emptyArray()
        val entries = JSONArray()
        children.sortedWith(compareBy<File>({ !it.isDirectory }, { it.name.lowercase(Locale.US) })).forEach { c ->
            val rel = c.relativeTo(rootDir().canonicalFile).path.replace(File.separatorChar, '/')
            entries.put(JSONObject().put("name", c.name).put("path", rel)
                .put("is_dir", c.isDirectory).put("size", if (c.isDirectory) 0L else c.length())
                .put("mtime_ms", c.lastModified()))
        }
        return JSONObject().put("ok", true).put("base", rootDir().canonicalPath)
            .put("path", shown).put("entries", entries)
    }

    fun fileDelete(path: String, recursive: Boolean): JSONObject {
        val (f, shown) = safeFile(path)
        if (shown.isEmpty()) throw IllegalArgumentException("不允许删除根目录")
        if (!f.exists()) throw IllegalArgumentException("文件不存在: $shown")
        val deleted = if (f.isDirectory) {
            if (!recursive) throw IllegalArgumentException("目标是目录，需 recursive=true")
            f.deleteRecursively()
        } else f.delete()
        return JSONObject().put("ok", true).put("path", shown).put("deleted", deleted)
    }
}
