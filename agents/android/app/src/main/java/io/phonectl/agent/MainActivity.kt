package io.phonectl.agent

import android.app.Activity
import android.content.Context
import android.content.Intent
import android.graphics.Color
import android.media.projection.MediaProjectionManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.view.Gravity
import android.view.WindowManager
import android.widget.LinearLayout
import android.widget.TextView

/** 前台界面：拉起常驻 AgentService 并显示连接状态；退出界面后服务仍保持在线。 */
class MainActivity : Activity() {
    companion object {
        const val ACTION_REQUEST_STREAM = "io.phonectl.agent.REQUEST_STREAM"
        const val ACTION_REQUEST_OVERLAY = "io.phonectl.agent.REQUEST_OVERLAY"
        private const val REQ_PROJECTION = 100
    }

    private lateinit var statusView: TextView

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            setPadding(48, 48, 48, 48)
        }
        val title = TextView(this).apply {
            text = "phone-ctl Agent"
            textSize = 26f
            setTextColor(Color.BLACK)
        }
        statusView = TextView(this).apply {
            text = "启动中…"
            textSize = 16f
            setTextColor(Color.DKGRAY)
            setPadding(0, 24, 0, 0)
        }
        root.addView(title)
        root.addView(statusView)
        setContentView(root)

        // 不在这里弹 POST_NOTIFICATIONS 授权框（会挡住自动启动；FGS 仍可运行，通知可在设置里手动允许）
        startForegroundService(Intent(this, AgentService::class.java))
        AgentRuntime.setListener { text ->
            runOnUiThread { statusView.text = text }
        }
        statusView.text = AgentRuntime.currentStatus()
        if (intent?.action == ACTION_REQUEST_STREAM) {
            requestProjection()
        } else if (intent?.action == ACTION_REQUEST_OVERLAY) {
            try {
                startActivity(Intent(
                    Settings.ACTION_MANAGE_OVERLAY_PERMISSION,
                    Uri.parse("package:$packageName")
                ).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
            } catch (e: Exception) {
                statusView.text = "无法打开悬浮窗授权页: ${e.message}"
            }
        }
    }

    private fun requestProjection() {
        val mpm = getSystemService(Context.MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
        startActivityForResult(mpm.createScreenCaptureIntent(), REQ_PROJECTION)
    }

    @Deprecated("Deprecated in Java")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode != REQ_PROJECTION) return
        if (resultCode == RESULT_OK && data != null) {
            val svc = Intent(this, AgentService::class.java).apply {
                action = AgentService.ACTION_START_PROJECTION
                putExtra("result_code", resultCode)
                putExtra("data", data)
            }
            startForegroundService(svc)
        } else {
            statusView.text = "已取消录屏授权（无法开启 H.264 推流）"
        }
    }
}
