package io.phonectl.agent

import kotlin.math.abs

data class ColorHit(val x: Int, val y: Int)

data class MultiColorPoint(val dx: Int, val dy: Int, val color: Int, val tolerance: Int)

/**
 * 纯 Kotlin 像素找色/多点找色（不依赖 Android，便于 JVM 单测）。
 * 颜色格式 "#RRGGBB"；容差按 RGB 各通道绝对差 <= tolerance 判定。
 */
object ColorMatcher {
    fun parseColor(hex: String): Int? {
        val s = hex.trim().removePrefix("#")
        if (s.length != 6) return null
        val v = s.toIntOrNull(16) ?: return null
        return (0xFF shl 24) or (v and 0xFFFFFF)
    }

    fun formatColor(color: Int): String =
        "#%06X".format(color and 0xFFFFFF)

    private fun near(pixel: Int, target: Int, tolerance: Int): Boolean {
        val t = tolerance.coerceIn(0, 255)
        val dr = abs(((pixel shr 16) and 0xFF) - ((target shr 16) and 0xFF))
        val dg = abs(((pixel shr 8) and 0xFF) - ((target shr 8) and 0xFF))
        val db = abs((pixel and 0xFF) - (target and 0xFF))
        return dr <= t && dg <= t && db <= t
    }

    private fun bounds(w: Int, h: Int, roi: IntArray?): IntArray {
        var x0 = 0
        var y0 = 0
        var x1 = w
        var y1 = h
        if (roi != null && roi.size >= 4) {
            x0 = roi[0].coerceIn(0, w)
            y0 = roi[1].coerceIn(0, h)
            x1 = (roi[0] + roi[2]).coerceIn(x0, w)
            y1 = (roi[1] + roi[3]).coerceIn(y0, h)
        }
        return intArrayOf(x0, y0, x1, y1)
    }

    /** 全屏/ROI 内按行扫描第一个满足容差的像素（返回像素坐标）。 */
    fun findColor(pixels: IntArray, w: Int, h: Int, color: Int,
                  tolerance: Int = 12, roi: IntArray? = null): ColorHit? {
        if (pixels.size < w * h || w <= 0 || h <= 0) return null
        val (x0, y0, x1, y1) = bounds(w, h, roi).toList()
        for (y in y0 until y1) {
            val row = y * w
            for (x in x0 until x1) {
                if (near(pixels[row + x], color, tolerance)) return ColorHit(x, y)
            }
        }
        return null
    }

    /**
     * 多点找色：第一个点为锚点（dx/dy 通常为 0,0），扫描匹配锚点后逐个校验其余点的颜色。
     * 返回锚点像素坐标。
     */
    fun findMultiColor(pixels: IntArray, w: Int, h: Int, points: List<MultiColorPoint>,
                       tolerance: Int = 12, roi: IntArray? = null): ColorHit? {
        if (points.isEmpty() || pixels.size < w * h || w <= 0 || h <= 0) return null
        val anchor = points.first()
        val (x0, y0, x1, y1) = bounds(w, h, roi).toList()
        val anchorTol = if (anchor.tolerance >= 0) anchor.tolerance else tolerance
        for (y in y0 until y1) {
            val row = y * w
            for (x in x0 until x1) {
                if (!near(pixels[row + x], anchor.color, anchorTol)) continue
                var ok = true
                for (i in 1 until points.size) {
                    val p = points[i]
                    val px = x + p.dx
                    val py = y + p.dy
                    if (px < x0 || px >= x1 || py < y0 || py >= y1) { ok = false; break }
                    val tol = if (p.tolerance >= 0) p.tolerance else tolerance
                    if (!near(pixels[py * w + px], p.color, tol)) { ok = false; break }
                }
                if (ok) return ColorHit(x, y)
            }
        }
        return null
    }
}
