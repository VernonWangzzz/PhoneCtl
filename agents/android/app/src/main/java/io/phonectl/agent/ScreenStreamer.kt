package io.phonectl.agent

import android.content.Context
import android.content.Intent
import android.hardware.display.DisplayManager
import android.hardware.display.VirtualDisplay
import android.media.MediaCodec
import android.media.MediaCodecInfo
import android.media.MediaFormat
import android.media.projection.MediaProjection
import android.media.projection.MediaProjectionManager
import android.os.Handler
import android.os.Looper

/** MediaProjection + MediaCodec H.264 硬件编码 → Agent 二进制帧（kind=3 H264 / kind=4 CONFIG）。 */
class ScreenStreamer(
    private val context: Context,
    private val send: (kind: Int, flags: Int, width: Int, height: Int, seq: Int, payload: ByteArray) -> Boolean,
) {
    private var projection: MediaProjection? = null
    private var virtualDisplay: VirtualDisplay? = null
    private var codec: MediaCodec? = null
    private var thread: Thread? = null
    @Volatile
    private var running = false

    @Synchronized
    fun start(resultCode: Int, data: Intent): Boolean {
        stop()
        val mpm = context.getSystemService(Context.MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
        val proj = mpm.getMediaProjection(resultCode, data) ?: return false
        val dm = context.resources.displayMetrics
        val sw = dm.widthPixels
        val sh = dm.heightPixels
        val scale = if (sw > 540) 540.0 / sw else 1.0
        val vw = ((sw * scale).toInt() / 2 * 2).coerceAtLeast(2)
        val vh = ((sh * scale).toInt() / 2 * 2).coerceAtLeast(2)
        val format = MediaFormat.createVideoFormat(MediaFormat.MIMETYPE_VIDEO_AVC, vw, vh).apply {
            setInteger(MediaFormat.KEY_COLOR_FORMAT, MediaCodecInfo.CodecCapabilities.COLOR_FormatSurface)
            setInteger(MediaFormat.KEY_BIT_RATE, 4_000_000)
            setInteger(MediaFormat.KEY_FRAME_RATE, 15)
            setInteger(MediaFormat.KEY_I_FRAME_INTERVAL, 1)
            setLong(MediaFormat.KEY_REPEAT_PREVIOUS_FRAME_AFTER, 100_000L)
            // 每个 IDR 前带 SPS/PPS：控制面重启/重连后新解码器从下一个关键帧即可恢复
            try {
                setInteger(MediaFormat.KEY_PREPEND_HEADER_TO_SYNC_FRAMES, 1)
            } catch (_: Exception) {
            }
        }
        val enc = MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_VIDEO_AVC)
        enc.configure(format, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE)
        val surface = enc.createInputSurface()
        enc.start()
        proj.registerCallback(object : MediaProjection.Callback() {
            override fun onStop() {
                stop()
            }
        }, Handler(Looper.getMainLooper()))
        val display = proj.createVirtualDisplay(
            "phonectl-agent", vw, vh, dm.densityDpi,
            DisplayManager.VIRTUAL_DISPLAY_FLAG_AUTO_MIRROR, surface, null, null
        )
        projection = proj
        virtualDisplay = display
        codec = enc
        running = true
        thread = Thread({ encodeLoop(enc, vw, vh) }, "phonectl-encoder").also {
            it.isDaemon = true
            it.start()
        }
        return true
    }

    private fun encodeLoop(enc: MediaCodec, width: Int, height: Int) {
        val info = MediaCodec.BufferInfo()
        var seq = 0
        while (running) {
            try {
                val idx = enc.dequeueOutputBuffer(info, 20_000L)
                if (idx == MediaCodec.INFO_TRY_AGAIN_LATER || idx == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED) continue
                if (idx < 0) continue
                val buf = enc.getOutputBuffer(idx)
                if (buf != null && info.size > 0) {
                    val payload = ByteArray(info.size)
                    buf.position(info.offset)
                    buf.get(payload, 0, info.size)
                    val isConfig = (info.flags and MediaCodec.BUFFER_FLAG_CODEC_CONFIG) != 0
                    val isKey = (info.flags and MediaCodec.BUFFER_FLAG_KEY_FRAME) != 0
                    val kind = if (isConfig) 4 else 3
                    val flags = (if (isConfig) 2 else 0) or (if (isKey) 1 else 0)
                    seq++
                    // 发送失败（如控制面重启瞬时断线）不能中断编码循环，等 WS 重连后继续发新帧
                    try {
                        send(kind, flags, width, height, seq, payload)
                    } catch (e: Exception) {
                        android.util.Log.w("PhonectlAgent", "stream send failed: ${e.javaClass.simpleName}")
                    }
                }
                enc.releaseOutputBuffer(idx, false)
            } catch (e: Exception) {
                android.util.Log.w("PhonectlAgent", "encoder loop stop: ${e.javaClass.simpleName}: ${e.message}")
                break
            }
        }
    }

    @Synchronized
    fun stop() {
        running = false
        try {
            thread?.join(300)
        } catch (_: Exception) {
        }
        thread = null
        val enc = codec
        codec = null
        if (enc != null) {
            try {
                enc.stop()
            } catch (_: Exception) {
            }
            try {
                enc.release()
            } catch (_: Exception) {
            }
        }
        val display = virtualDisplay
        virtualDisplay = null
        try {
            display?.release()
        } catch (_: Exception) {
        }
        val proj = projection
        projection = null
        try {
            proj?.stop()
        } catch (_: Exception) {
        }
    }
}
