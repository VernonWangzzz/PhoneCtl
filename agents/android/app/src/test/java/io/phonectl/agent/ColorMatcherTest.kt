package io.phonectl.agent

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class ColorMatcherTest {
    private fun img(w: Int, h: Int, fill: Int): IntArray = IntArray(w * h) { fill }

    @Test
    fun parsesHexColorsAndRejectsInvalid() {
        assertEquals(0xFF112233.toInt(), ColorMatcher.parseColor("#112233"))
        assertEquals(0xFFAABBCC.toInt(), ColorMatcher.parseColor("aabbcc"))
        assertNull(ColorMatcher.parseColor("#12345"))
        assertNull(ColorMatcher.parseColor("zzzzzz"))
        assertEquals("#AABBCC", ColorMatcher.formatColor(0xFFAABBCC.toInt()))
    }

    @Test
    fun findColorRespectsToleranceAndRoi() {
        val w = 20
        val h = 10
        val px = img(w, h, 0xFF000000.toInt())
        px[3 * w + 5] = 0xFF204060.toInt()
        val target = 0xFF204060.toInt()
        assertEquals(ColorHit(5, 3), ColorMatcher.findColor(px, w, h, target, 0))
        // 容差不足找不到，容差 20 可以
        assertNull(ColorMatcher.findColor(px, w, h, 0xFF305070.toInt(), 10))
        assertEquals(ColorHit(5, 3), ColorMatcher.findColor(px, w, h, 0xFF305070.toInt(), 20))
        // ROI 把命中点排除
        assertNull(ColorMatcher.findColor(px, w, h, target, 0, intArrayOf(0, 0, 5, 10)))
        assertEquals(ColorHit(5, 3), ColorMatcher.findColor(px, w, h, target, 0, intArrayOf(5, 3, 2, 2)))
    }

    @Test
    fun findMultiColorChecksAllOffsets() {
        val w = 10
        val h = 10
        val px = img(w, h, 0xFF000000.toInt())
        px[4 * w + 2] = 0xFFFF0000.toInt()
        px[4 * w + 4] = 0xFF00FF00.toInt()
        px[6 * w + 2] = 0xFF0000FF.toInt()
        val pts = listOf(
            MultiColorPoint(0, 0, 0xFFFF0000.toInt(), -1),
            MultiColorPoint(2, 0, 0xFF00FF00.toInt(), -1),
            MultiColorPoint(0, 2, 0xFF0000FF.toInt(), -1),
        )
        assertEquals(ColorHit(2, 4), ColorMatcher.findMultiColor(px, w, h, pts, 0))
        // 改掉一个点后应找不到
        px[6 * w + 2] = 0xFF000000.toInt()
        assertNull(ColorMatcher.findMultiColor(px, w, h, pts, 0))
    }
}
