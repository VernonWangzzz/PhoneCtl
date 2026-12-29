from __future__ import annotations

from phonectl.devices.drivers.wda import TOOL_ALIAS


def test_pua_client_serializes_concurrent_calls(tmp_path):
    import threading
    import time

    from phonectl.devices.drivers.wda import PuaClient

    c = PuaClient(tmp_path, tmp_path)
    c.start = lambda: None  # 不真的起子进程
    state = {"active": 0, "max": 0}

    def fake_rpc(method, params, timeout=60):
        state["active"] += 1
        state["max"] = max(state["max"], state["active"])
        time.sleep(0.05)
        state["active"] -= 1
        return {"content": [{"type": "text", "text": "{}"}]}

    c._rpc = fake_rpc
    threads = [threading.Thread(target=lambda: c.call("observe", {}, timeout=5)) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    assert state["max"] == 1, "PuaClient 必须串行化并发调用（iPhone Use 单会话）"


def test_all_driver_tool_names_alias_to_pua_tools():
    """WdaDriver 里直接写的工具名（launch_app / press_button / type_text ...）必须都有 pua_ 别名。"""
    used = {"observe", "screenshot", "type_text", "swipe", "launch_app", "press_button",
            "tap", "screen_action", "wait", "setup", "ready", "apps"}
    missing = sorted(t for t in used if t not in TOOL_ALIAS and not t.startswith("pua_"))
    # screenshot 走 observe(mode=screenshot)，不是独立工具
    missing = [t for t in missing if t != "screenshot"]
    assert missing == [], f"missing aliases: {missing}"
    assert all(v.startswith("pua_") for v in TOOL_ALIAS.values())


def test_snap_bottom_edge_swipe_for_ios_home_gesture():
    """iOS 底部上滑回主屏：底部 4% 带内向上拖拽要把起点吸附到 h-3；其它情况原样返回。"""
    from phonectl.devices.drivers.wda import snap_bottom_edge_swipe

    w, h = 402, 874
    # 用户真机手势 (0.48,0.99)->(0.61,0.41)：吸附
    x1, y1, x2, y2, snapped = snap_bottom_edge_swipe(0.48 * w, 0.99 * h, 0.61 * w, 0.41 * h, w, h)
    assert snapped is True and y1 == h - 3 and y2 == 0.41 * h
    # 已经贴底 (0.995) 也吸附（y=870 实测有效）
    assert snap_bottom_edge_swipe(201, 0.995 * h, 201, 0.3 * h, w, h)[4] is True
    # 中屏上划（滚动）：不动
    assert snap_bottom_edge_swipe(201, 0.6 * h, 201, 0.3 * h, w, h)[4] is False
    # 向下拖（从底部往下没有空间）：不动
    assert snap_bottom_edge_swipe(201, 0.99 * h, 201, 1.2 * h, w, h)[4] is False
    # 位移太小（<10% 屏高）：不当作系统手势
    assert snap_bottom_edge_swipe(201, 0.99 * h, 201, 0.95 * h, w, h)[4] is False
    # 水平漂移过大（斜着滑）：不吸附，避免误触回主屏
    assert snap_bottom_edge_swipe(10, 0.99 * h, 390, 0.6 * h, w, h)[4] is False
