package io.phonectl.agent

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class NodeSelectorTest {
    private val nodes = listOf(
        NodeRec(type = "TextView", label = "通用", name = "com.settings:id/title", rect = listOf(10, 20, 100, 40), clickable = true),
        NodeRec(type = "TextView", label = "关于本机", name = "com.settings:id/title", rect = listOf(10, 120, 100, 40), clickable = true),
        NodeRec(type = "EditText", label = "", name = "com.settings:id/search", value = "搜索设置", rect = listOf(10, 200, 200, 50)),
        NodeRec(type = "Button", label = "确定", name = "", rect = listOf(10, 300, 100, 40), clickable = true, enabled = false),
    )

    @Test
    fun exactAndContainsAndRegex() {
        assertEquals(1, NodeSelector(text = "通用").find(nodes).size)
        assertEquals(1, NodeSelector(textContains = "本机").find(nodes).size)
        assertEquals(1, NodeSelector(textMatches = "^关.*$").find(nodes).size)
        assertEquals("关于本机", NodeSelector(textMatches = "本机").first(nodes)?.label)
    }

    @Test
    fun idClassFlagsAndExclude() {
        assertEquals(2, NodeSelector(id = ":id/title").find(nodes).size)
        assertEquals(1, NodeSelector(id = "title", clickable = true, excludeText = "关于").find(nodes).size)
        assertEquals(1, NodeSelector(className = "EditText").find(nodes).size)
        assertEquals(1, NodeSelector(className = "Button", enabled = false).find(nodes).size)
        assertNull(NodeSelector(text = "不存在").first(nodes))
        assertFalse(NodeSelector(text = "确定", enabled = true).matches(nodes[3]))
    }

    @Test
    fun parseMapSupportsAliases() {
        val sel = NodeSelector.parse(mapOf("text_contains" to "通用", "clickable" to true))
        assertTrue(sel.matches(nodes[0]))
        val sel2 = NodeSelector.parse(mapOf("textMatches" to "设置", "visible" to true))
        assertEquals(1, sel2.find(nodes).size)
    }
}
