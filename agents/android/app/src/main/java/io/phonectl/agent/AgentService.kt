package io.phonectl.agent

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder

/** 常驻前台服务：持有 AgentRuntime WebSocket 连接，退到后台/息屏后保持在线；可升级为 mediaProjection 类型。 */
class AgentService : Service() {
    companion object {
        const val ACTION_START_PROJECTION = "io.phonectl.agent.START_PROJECTION"
        private const val CHANNEL_ID = "phonectl-agent"
        private const val NOTIF_ID = 1
    }

    override fun onCreate() {
        super.onCreate()
        val manager = getSystemService(NotificationManager::class.java)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O && manager.getNotificationChannel(CHANNEL_ID) == null) {
            val ch = NotificationChannel(CHANNEL_ID, "phone-ctl Agent", NotificationManager.IMPORTANCE_LOW)
            ch.description = "Agent 连接状态"
            manager.createNotificationChannel(ch)
        }
        startForegroundCompat(false)
        AgentRuntime.start(applicationContext)
    }

    private fun buildNotification(): Notification {
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            Notification.Builder(this, CHANNEL_ID)
                .setSmallIcon(android.R.drawable.stat_notify_sync)
                .setContentTitle("phone-ctl Agent")
                .setContentText("自动化服务运行中")
                .setOngoing(true)
                .build()
        } else {
            @Suppress("DEPRECATION")
            Notification.Builder(this)
                .setSmallIcon(android.R.drawable.stat_notify_sync)
                .setContentTitle("phone-ctl Agent")
                .setContentText("自动化服务运行中")
                .setOngoing(true)
                .build()
        }
    }

    private fun startForegroundCompat(withProjection: Boolean) {
        val notif = buildNotification()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            var types = ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE
            if (withProjection) types = types or ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION
            startForeground(NOTIF_ID, notif, types)
        } else if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q && withProjection) {
            startForeground(NOTIF_ID, notif, ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION)
        } else {
            startForeground(NOTIF_ID, notif)
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_START_PROJECTION) {
            val resultCode = intent.getIntExtra("result_code", 0)
            @Suppress("DEPRECATION")
            val data = intent.getParcelableExtra<Intent>("data")
            if (resultCode == android.app.Activity.RESULT_OK && data != null) {
                // Android 14+ 要求先以 mediaProjection 类型处于前台，再 getMediaProjection
                startForegroundCompat(true)
                AgentRuntime.startProjection(resultCode, data)
            }
        }
        return START_STICKY
    }

    override fun onBind(intent: Intent?): IBinder? = null
}
