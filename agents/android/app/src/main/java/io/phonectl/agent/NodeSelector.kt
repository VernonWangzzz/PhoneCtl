package io.phonectl.agent

/** 节点快照（不依赖 Android 类，便于 JVM 单测选择器）。rect = [left, top, width, height] 像素。 */
data class NodeRec(
    val type: String,
    val label: String,
    val name: String,
    val value: String = "",
    val rect: List<Int>,
    val clickable: Boolean = false,
    val enabled: Boolean = true,
    val visible: Boolean = true,
)

/**
 * 节点选择器（传统自动化语义的最小实现）：text/包含/正则、viewId、class、clickable/enabled/visible、排除词。
 * 后续 M15 扩展多条件 AND/OR、相对定位。
 */
data class NodeSelector(
    val text: String? = null,
    val textContains: String? = null,
    val textMatches: String? = null,
    val desc: String? = null,
    val id: String? = null,
    val className: String? = null,
    val clickable: Boolean? = null,
    val enabled: Boolean? = null,
    val visible: Boolean? = null,
    val excludeText: String? = null,
) {
    fun matches(n: NodeRec): Boolean {
        val joined = listOf(n.label, n.value, n.name).filter { it.isNotEmpty() }.joinToString(" ")
        if (text != null && n.label != text && n.value != text) return false
        if (textContains != null && !joined.contains(textContains)) return false
        if (textMatches != null && !Regex(textMatches).containsMatchIn(joined)) return false
        if (desc != null && !n.label.contains(desc) && !n.value.contains(desc)) return false
        if (id != null && !n.name.contains(id)) return false
        if (className != null) {
            val simple = n.type.substringAfterLast('.')
            if (simple != className) return false
        }
        if (clickable != null && n.clickable != clickable) return false
        if (enabled != null && n.enabled != enabled) return false
        if (visible != null && n.visible != visible) return false
        if (excludeText != null && excludeText.isNotEmpty() && joined.contains(excludeText)) return false
        return true
    }

    fun find(nodes: List<NodeRec>): List<NodeRec> = nodes.filter(::matches)
    fun first(nodes: List<NodeRec>): NodeRec? = find(nodes).firstOrNull()

    companion object {
        fun parse(map: Map<String, Any?>): NodeSelector = NodeSelector(
            text = map["text"] as? String,
            textContains = (map["textContains"] ?: map["text_contains"] ?: map["contains"]) as? String,
            textMatches = (map["textMatches"] ?: map["text_matches"] ?: map["regex"]) as? String,
            desc = (map["desc"] ?: map["descContains"]) as? String,
            id = map["id"] as? String,
            className = (map["className"] ?: map["class"]) as? String,
            clickable = map["clickable"] as? Boolean,
            enabled = map["enabled"] as? Boolean,
            visible = map["visible"] as? Boolean,
            excludeText = (map["excludeText"] ?: map["exclude_text"]) as? String,
        )
    }
}
