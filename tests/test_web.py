"""设备墙 Web（v2：多文件 ES Modules）契约测试。

历史上这些断言都是对单文件 web/index.html 的字符串匹配；v2 拆成 index.html + css/*.css + js/*.js 后，
统一用 `_all_web()` 读全部前端资源做断言（保持旧契约不丢），另加模块结构 / JS 语法 / 无外链测试。
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

WEB_DIR = Path(__file__).resolve().parents[1] / "web"
WEB = WEB_DIR / "index.html"


def _all_web() -> str:
    parts = [WEB.read_text()]
    for sub in ("js", "css"):
        for p in sorted((WEB_DIR / sub).glob("*.*")):
            parts.append(p.read_text())
    return "\n".join(parts)


def test_web_multi_grid_and_sync():
    html = _all_web()
    assert "locked" in html
    assert "请解锁" in html
    assert "stateLabel" in html
    assert "刷新" in html
    # token 支持 URL 带入
    assert "URLSearchParams(location.search).get('token')" in html
    # MJPEG 流 + 同步广播
    assert "/stream?token=" in html
    assert "同步模式" in html
    assert "/groups/adhoc/actions" in html
    assert "jitter_ms: 300" in html
    # 图片加载完成后再算点击坐标（contain 映射）
    assert "pointOnScreen" in html and "naturalWidth" in html
    # M11 录制 + 流程编辑
    assert "/record/start" in html and "/record/stop" in html
    assert "flowJson" in html and "/flows/save" in html and "/flows/validate" in html
    # M12 AI 对话
    assert "sendChat" in html and "/api/chat" in html and "chatLog" in html
    # M13 锁屏重试按钮
    assert "retryDevice" in html and "/repair" in html and "我已解锁" in html
    # 画面滑动（pointer 手势 → /swipe 或同步广播）
    assert "pointerdown" in html and "pointerup" in html and "swipeAt" in html and "/swipe" in html


def test_web_hide_offline_by_default():
    html = _all_web()
    assert "showOffline" in html and "显示离线" in html
    assert "phonectl_show_offline" in html
    assert "无在线设备（勾选「显示离线」可查看已断开设备）" in html
    # v2：可见性过滤在 store.visibleDevices()，离线判定写成 d.state === 'offline'
    assert "d.state === 'offline'" in html


def test_web_stream_resilience_ui():
    html = _all_web()
    # 3s 轮询设备状态（可见性感知）+ 锁屏/离线遮罩 + 自动重连
    assert "document.visibilityState !== 'hidden') devices.loadDevices()" in html
    assert "}, 3000)" in html
    assert "setOverlay" in html and "stateById" in html
    assert "已锁屏：请解锁并保持亮屏" in html and "暂无画面，重试中" in html
    assert "img.onload" in html


def test_web_v2_structure():
    """v2：shell + CSS + ES Modules；dock tab / 抽屉 / 检查器 / toast / press 端点都在。"""
    html = WEB.read_text()
    assert '<script type="module" src="/web/js/main.js' in html
    assert '<link rel="stylesheet" href="/web/css/tokens.css' in html
    for p in (
        "css/tokens.css", "css/base.css", "css/layout.css", "css/devices.css", "css/dock.css", "css/inspector.css",
        "js/api.js", "js/store.js", "js/icons.js", "js/devices.js", "js/device-panel.js", "js/actions.js",
        "js/inspector.js", "js/flows.js", "js/runs.js", "js/scripts.js", "js/files.js", "js/schedules.js",
        "js/chat.js", "js/dock.js", "js/shortcuts.js", "js/main.js",
        "js/client-banner.js", "js/client-settings.js", "js/client-about.js",
    ):
        assert (WEB_DIR / p).is_file(), f"缺少 {p}"

    # 客户端（强客户端 M2）：环境自检卡片 + AI 设置弹层
    js2 = _all_web()
    assert 'id="clientBanner"' in html and "/client/status" in js2 and "phonectl_hide_env_banner" in js2
    assert "环境自检" in js2 and "不再提示" in js2 and "重新检测" in js2
    assert 'id="llmDlg"' in html and "/client/llm" in js2 and 'id="llmSettingsBtn"' in html
    assert "AI 设置" in html

    # 客户端（强客户端 M4）：关于 / 更新面板
    assert 'id="aboutDlg"' in html and 'id="aboutBtn"' in html
    for el_id in ("aboutInfo", "aboutUpdate", "aboutCheckBtn", "aboutDownloadBtn", "aboutApplyBtn",
                  "aboutCloseBtn"):
        assert f'id="{el_id}"' in html, el_id
    assert "/client/update" in js2 and "/client/update/download" in js2 and "/client/update/apply" in js2
    assert "关于" in html and "检查更新" in html

    # dock：7 个 tab + 7 个 panel 一一对应
    tabs = set(re.findall(r'data-tab="([a-z]+)"', html))
    panels = set(re.findall(r'data-panel="([a-z]+)"', html))
    assert tabs == {"flows", "runs", "chat", "scripts", "files", "schedules", "inspector"}
    assert tabs == panels
    assert 'role="tablist"' in html and 'role="tab"' in html and 'role="tabpanel"' in html

    # 抽屉 / 帮助 / toast / 侧栏拖动手柄都在
    for el_id in ("drawer", "overlay", "toasts", "kbdHelp", "moreMenu", "connState", "devSearch", "dockResizer", "gridHelpBtn"):
        assert f'id="{el_id}"' in html, el_id

    js = _all_web()
    # 单台操作：press 端点、截图下载、检查器草稿、运行时间线 SSE
    assert "/press" in js and "button: key" in js
    assert "downloadBlob" in js
    assert "phonectl_draft_steps" in js
    assert "EventSource(`/runs/" in js
    # 侧栏宽度可拖动 + 持久化
    assert "phonectl_dock_w" in js and "col-resize" in js and "initDockResizer" in js
    # 抽屉全屏 / Shift 连选 / 日志复制 / 按键占位
    assert "classList.toggle('full'" in js and "#drawer.full" in _all_web()
    assert "ev.shiftKey" in js and "rangeSelectTo" in js
    assert "addLogCopyButtons" in js and "log-tools" in js
    assert "驱动暂不支持" in js and "disabled title=" in js
    # 卡片流懒加载：IntersectionObserver + 出视区断流
    assert "IntersectionObserver" in js and "stopStream" in js and "cleanupCard" in js
    # 操作说明弹层含「画布操作」；hint 只留 4 条短提示
    assert "画布操作" in html and "操作说明" in html
    # 弹层用纯 CSS 复选框开关（不依赖模块 JS 缓存）：label(for=helpToggle) + :checked ~ #kbdHelp
    assert 'for="helpToggle"' in html and 'id="helpToggle"' in html
    # 底部提示条 + 热更新提示
    assert 'class="hintbar"' in html and 'class="k"' in html and 'id="updateBar"' in html
    assert "checkWebRev" in js and "/web/rev" in js
    assert "#helpToggle:checked ~ #kbdHelp" in _all_web()
    assert "已暂停（滚回可视区自动恢复）" in js
    # v2 全部 addEventListener，不再用内联 onclick
    assert ' onclick="' not in html


def test_web_title_and_favicon_unified():
    """标签页标题与 Agent 会话页（PhoneCtl Agent · 手机控制）同一命名风格，并用同一 logo 做 favicon。"""
    html = WEB.read_text()
    assert "<title>PhoneCtl 设备墙 · 手机控制</title>" in html
    assert 'rel="icon"' in html and "/web/favicon.svg" in html
    svg = (WEB_DIR / "favicon.svg").read_text()
    assert "<linearGradient" in svg and "#2563EB" in svg and "#4F46E5" in svg
    designer = (WEB_DIR / "designer.html").read_text()
    assert "<title>PhoneCtl UI 设计器 · 手机控制</title>" in designer


def test_web_no_external_links():
    """零外网依赖：设备墙前端（不含 designer 的 Monaco CDN）不得出现 http(s) 外链。"""
    for p in [WEB, *sorted((WEB_DIR / "js").glob("*.js")), *sorted((WEB_DIR / "css").glob("*.css"))]:
        text = p.read_text()
        m = re.findall(r"https?://[^\s\"'<>)]+", text)
        assert not m, f"{p.name} 含外链: {m[:3]}"


def test_web_js_syntax():
    node = shutil.which("node")
    if not node:
        pytest.skip("node 不在 PATH")
    exe = str(node)
    for p in sorted((WEB_DIR / "js").glob("*.js")):
        r = subprocess.run([exe, "--check", str(p)], capture_output=True, text=True)
        assert r.returncode == 0, f"{p.name}: {r.stderr}"
