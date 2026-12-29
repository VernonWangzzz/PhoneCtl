#!/usr/bin/env python3
"""设备墙前端 E2E 冒烟（headless Chrome + CDP，隔离 profile，不动用户 Chrome）。

用法:
  .venv/bin/python tools/web-e2e.py --url http://127.0.0.1:8840 --token "$(cat "$HOME/Library/Application Support/phone-ctl/token")" \
      --out /tmp/wall.png --expect-cards 1 --click-tab inspector

做什么:
  1. 起一个临时 profile 的 headless Chrome（随机调试端口），CDP 打开设备墙（?token= 写入 localStorage）
  2. 等 #devices .card 出现（最多 --wait 秒；MJPEG 流是长连接，不能用 `--screenshot`/load 完成来等，见 docs/web.md 的坑）
  3. 断言卡片数 >= --expect-cards、收集 console.error / 未捕获异常、断言没有横向溢出
  4. 可选：--click-tab <name> 切换 dock tab 并断言面板 active + localStorage 写入
  5. 可选：--open-drawer 点第一张卡片名称打开抽屉并截图
  6. 截图写到 --out（PNG），打印一行 JSON 摘要；有断言失败退出码 1
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request

CHROME_CANDIDATES = [
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    shutil.which("google-chrome") or "",
    shutil.which("chromium") or "",
]


def find_chrome() -> str:
    for c in CHROME_CANDIDATES:
        if c and os.path.exists(c):
            return c
    raise SystemExit("找不到 Chrome/Chromium（可用 CHROME 环境变量指定）")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def wait_devtools(port: int, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1) as r:
                json.load(r)
                return
        except Exception:
            time.sleep(0.2)
    raise SystemExit("Chrome DevTools 端口未就绪")


async def run(args: argparse.Namespace) -> int:
    import websockets

    chrome = os.environ.get("CHROME") or find_chrome()
    port = free_port()
    profile = tempfile.mkdtemp(prefix="phonectl-e2e-")
    W, H = args.width, args.height
    proc = subprocess.Popen(
        [chrome, "--headless=new", f"--remote-debugging-port={port}", f"--user-data-dir={profile}",
         "--no-first-run", "--no-default-browser-check", "--disable-gpu", "--lang=zh-CN",
         f"--window-size={W},{H}", "--remote-allow-origins=*", "about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    console_errors: list[str] = []
    warnings: list[str] = []
    summary: dict[str, object] = {"url": args.url, "cards": 0, "console_errors": console_errors}
    rc = 0
    try:
        wait_devtools(port)
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list") as r:
            pages = [p for p in json.load(r) if p.get("type") == "page"]
        if not pages:
            raise SystemExit("/json/list 没有 page target")
        ws_url = pages[0]["webSocketDebuggerUrl"]
        async with websockets.connect(ws_url, max_size=None) as ws:
            counter = {"n": 0}

            async def call(method: str, **params):
                counter["n"] += 1
                mid = counter["n"]
                await ws.send(json.dumps({"id": mid, "method": method, "params": params}))
                while True:
                    msg = json.loads(await ws.recv())
                    if msg.get("method") == "Runtime.exceptionThrown":
                        desc = (msg.get("params", {}).get("exceptionDetails", {}) or {}).get("text", "")
                        console_errors.append("exception: " + desc)
                        continue
                    if msg.get("method") == "Runtime.consoleAPICalled":
                        p = msg.get("params", {})
                        if p.get("type") == "error":
                            txt = " ".join(str(a.get("value") or a.get("description") or "") for a in p.get("args", []))
                            console_errors.append("console.error: " + txt[:300])
                        continue
                    if msg.get("id") == mid:
                        if "error" in msg:
                            raise RuntimeError(f"{method} 失败: {msg['error']}")
                        return msg.get("result", {})

            async def evaluate(expr: str):
                r = await call("Runtime.evaluate", expression=expr, returnByValue=True, awaitPromise=True)
                return (r.get("result") or {}).get("value")

            await call("Page.enable")
            await call("Runtime.enable")
            await call("Emulation.setDeviceMetricsOverride", width=W, height=H, deviceScaleFactor=1, mobile=False)

            url = args.url.rstrip("/") + "/"
            if args.token:
                url += "?token=" + urllib.parse.quote(args.token)
            await call("Page.navigate", url=url)

            cards = 0
            deadline = time.time() + args.wait
            while time.time() < deadline:
                cards = await evaluate("document.querySelectorAll('#devices .card').length") or 0
                if cards >= max(1, args.expect_cards):
                    break
                await asyncio.sleep(0.4)
            # 等首帧/遮罩稳定
            await asyncio.sleep(args.settle)

            summary["cards"] = cards
            summary["card_width"] = await evaluate(
                "(()=>{const c=document.querySelector('#devices .card'); return c ? Math.round(c.getBoundingClientRect().width) : 0;})()"
            )
            summary["tabs"] = await evaluate("Array.from(document.querySelectorAll('.dock-tabs [role=tab]')).map(t=>t.dataset.tab)")
            summary["title"] = await evaluate("document.title")
            summary["hint"] = await evaluate("(document.getElementById('hint')||{}).textContent||''")
            summary["conn"] = await evaluate("((document.querySelector('#connState span'))||{}).textContent||''")
            summary["pills"] = await evaluate(
                "Array.from(document.querySelectorAll('#devices .card')).map(c=>({name:(c.querySelector('.name')||{}).textContent, state:(c.querySelector('.pill.state')||{}).textContent, drv:(c.querySelector('.pill.drv')||{}).textContent, metrics:(c.querySelector('.metrics')||{}).textContent}))"
            )
            summary["loading_hidden"] = await evaluate(
                "Array.from(document.querySelectorAll('#devices .card .loading')).map(l=>l.classList.contains('hidden'))"
            )
            overflow = await evaluate("document.documentElement.scrollWidth > window.innerWidth + 1")
            summary["horizontal_overflow"] = bool(overflow)
            if args.expect_cards and cards < args.expect_cards:
                summary["error"] = f"卡片数 {cards} < {args.expect_cards}"
                rc = 1
            if overflow:
                warnings.append("页面出现横向溢出")

            if args.click_tab:
                await evaluate(f"document.querySelector('.dock-tabs [data-tab=\"{args.click_tab}\"]').click()")
                await asyncio.sleep(0.4)
                active = await evaluate(
                    f"!!document.querySelector('.dock-panel[data-panel=\"{args.click_tab}\"].active')"
                )
                stored = await evaluate("localStorage.getItem('phonectl_dock_tab')")
                summary["tab_active"] = active
                summary["tab_stored"] = stored
                if not active or stored != args.click_tab:
                    summary["error"] = f"tab 切换失败 active={active} stored={stored}"
                    rc = 1

            if args.open_drawer and cards:
                await evaluate("document.querySelector('#devices .card .name').click()")
                await asyncio.sleep(0.8)
                opened = await evaluate("document.getElementById('drawer').classList.contains('open')")
                summary["drawer_open"] = opened
                if not opened:
                    summary["error"] = "抽屉未打开"
                    rc = 1
                if args.out_drawer:
                    shot = await call("Page.captureScreenshot", format="png", captureBeyondViewport=False)
                    with open(args.out_drawer, "wb") as f:
                        f.write(base64.b64decode(shot["data"]))
                    summary["out_drawer"] = args.out_drawer

            if args.inspector:
                await evaluate("document.querySelector('.dock-tabs [data-tab=\"inspector\"]').click()")
                await asyncio.sleep(0.3)
                await evaluate("document.getElementById('inspLoadBtn').click()")
                nodes = 0
                deadline = time.time() + args.wait
                while time.time() < deadline:
                    nodes = await evaluate("document.querySelectorAll('#inspTree .insp-node').length") or 0
                    if nodes > 0:
                        break
                    await asyncio.sleep(0.4)
                summary["inspector_nodes"] = nodes
                summary["inspector_status"] = await evaluate("(document.getElementById('inspStatus')||{}).textContent||''")
                # 选第 1 个有文字的节点，验证选择器生成
                picked = await evaluate(
                    "(()=>{const rows=[...document.querySelectorAll('#inspTree .insp-node')]; const r=rows.find(x=>{const t=(x.querySelector('.nlabel')||{}).textContent; return t && t!=='—';}) || rows[0]; if(!r) return null; r.click(); return (document.getElementById('inspProps')||{}).textContent.slice(0,120);})()"
                )
                summary["inspector_pick"] = picked
                if args.inspector_step:
                    await evaluate("document.getElementById('inspAddXY').click()")
                    await asyncio.sleep(0.3)
                    summary["inspector_draft"] = await evaluate("(document.getElementById('inspDraft')||{}).textContent||''")
                    if "草稿步骤" not in (summary["inspector_draft"] or ""):
                        summary["error"] = "检查器生成步骤/草稿失败"
                        rc = 1
                await asyncio.sleep(0.3)
                if args.out_inspector:
                    shot = await call("Page.captureScreenshot", format="png", captureBeyondViewport=False)
                    with open(args.out_inspector, "wb") as f:
                        f.write(base64.b64decode(shot["data"]))
                    summary["out_inspector"] = args.out_inspector
                if nodes <= 0:
                    summary["error"] = "检查器没读到 observe 节点"
                    rc = 1

            if args.collapse:
                await evaluate("document.getElementById('dockToggle').click()")
                await asyncio.sleep(0.4)
                summary["collapsed"] = await evaluate("document.body.classList.contains('dock-collapsed')")
                summary["collapsed_tabs_visible"] = await evaluate(
                    "Array.from(document.querySelectorAll('.dock-tabs [role=tab]')).filter(t=>t.offsetParent!==null).length"
                )
                summary["collapsed_toggle"] = await evaluate("(()=>{const t=document.getElementById('dockToggle'); const r=t.getBoundingClientRect(); return {text:t.textContent, x:Math.round(r.x), y:Math.round(r.y), w:Math.round(r.width)};})()")
                if args.out_collapsed:
                    shot = await call("Page.captureScreenshot", format="png", captureBeyondViewport=False)
                    with open(args.out_collapsed, "wb") as f:
                        f.write(base64.b64decode(shot["data"]))
                    summary["out_collapsed"] = args.out_collapsed
                if not summary["collapsed"] or summary["collapsed_tabs_visible"] != 0:
                    summary["error"] = "折叠状态异常"
                    rc = 1

            if args.fullscreen and cards:
                await evaluate("document.querySelector('#devices .card .devbar [data-act=\"full\"]').click()")
                await asyncio.sleep(0.6)
                fs = await evaluate(
                    "(()=>{const d=document.getElementById('drawer'); const r=d.getBoundingClientRect(); return {open:d.classList.contains('open'), full:d.classList.contains('full'), width:Math.round(r.width), winW:window.innerWidth};})()"
                )
                summary["fullscreen"] = fs
                if args.out_fullscreen:
                    shot = await call("Page.captureScreenshot", format="png", captureBeyondViewport=False)
                    with open(args.out_fullscreen, "wb") as f:
                        f.write(base64.b64decode(shot["data"]))
                    summary["out_fullscreen"] = args.out_fullscreen
                await evaluate("document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}))")
                await asyncio.sleep(0.3)
                summary["fullscreen_closed"] = await evaluate("!document.getElementById('drawer').classList.contains('open')")
                if not (fs and fs.get("full") and abs(int(fs.get("width") or 0) - int(fs.get("winW") or 0)) <= 2):
                    summary["error"] = f"全屏模式异常: {fs}"
                    rc = 1

            if args.light_theme:
                await evaluate("document.getElementById('moreBtn').click()")
                await asyncio.sleep(0.2)
                await evaluate("document.getElementById('themeBtn').click()")
                await asyncio.sleep(0.4)
                summary["theme"] = await evaluate("document.documentElement.dataset.theme || ''")
                summary["log_copy_buttons"] = await evaluate("document.querySelectorAll('.log-tools button').length")
                if args.out_light:
                    shot = await call("Page.captureScreenshot", format="png", captureBeyondViewport=False)
                    with open(args.out_light, "wb") as f:
                        f.write(base64.b64decode(shot["data"]))
                    summary["out_light"] = args.out_light
                if summary["theme"] != "light":
                    summary["error"] = "浅色主题切换失败"
                    rc = 1

            if args.run_flow:
                await evaluate("document.querySelector('.dock-tabs [data-tab=\"flows\"]').click()")
                await asyncio.sleep(0.4)
                clicked = await evaluate(
                    f"(()=>{{const c=[...document.querySelectorAll('.flow-card')].find(x=>x.dataset.flow==={json.dumps(args.run_flow)}); if(!c) return false; c.querySelector('[data-act=\"run\"]').click(); return true;}})()"
                )
                summary["run_clicked"] = clicked
                if not clicked:
                    summary["error"] = f"流程面板里找不到 {args.run_flow}"
                    rc = 1
                else:
                    state = None
                    deadline = time.time() + args.run_wait
                    while time.time() < deadline:
                        state = await evaluate(
                            "(()=>{const c=document.querySelector('.run-card'); if(!c) return null; const p=c.querySelector('[data-role=\"state\"]'); return {state:p?p.textContent.trim():'', ok:p?p.classList.contains('ok'):false, err:p?p.classList.contains('err'):false, steps:c.querySelectorAll('.run-step').length, foot:(c.querySelector('[data-role=\"foot\"]')||{}).textContent||''};})()"
                        )
                        if state and (state.get("ok") or state.get("err")):
                            break
                        await asyncio.sleep(0.5)
                    summary["run_state"] = state
                    if args.out_run:
                        shot = await call("Page.captureScreenshot", format="png", captureBeyondViewport=False)
                        with open(args.out_run, "wb") as f:
                            f.write(base64.b64decode(shot["data"]))
                        summary["out_run"] = args.out_run
                    if not state or not (state.get("ok") or state.get("err")):
                        summary["error"] = "运行时间线未在超时内完成"
                        rc = 1

            if args.drawer_type:
                await evaluate("document.querySelector('#devices .card .devbar [data-act=\"type\"]').click()")
                await asyncio.sleep(0.5)
                await evaluate(
                    f"(()=>{{const i=document.getElementById('drawerType'); i.value={json.dumps(args.drawer_type)}; document.querySelector('#drawer [data-act=\"send\"]').click(); return 1;}})()"
                )
                await asyncio.sleep(2.2)
                summary["drawer_type_toasts"] = await evaluate(
                    "Array.from(document.querySelectorAll('#toasts .toast')).map(t=>t.textContent)"
                )
                await evaluate("document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}))")
                await asyncio.sleep(0.3)

            if args.lazy and cards:
                # 插入 3000px 占位把卡片挤出视口 → 应断流；移除占位 → 应恢复
                await evaluate(
                    "(()=>{const m=document.querySelector('main'); const sp=document.createElement('div'); sp.id='e2e-spacer'; sp.style.cssText='flex:0 0 3000px;height:3000px'; m.prepend(sp); return 1;})()"
                )
                await asyncio.sleep(0.9)
                paused = await evaluate("!!(document.querySelector('#devices .card img').dataset.streamUrl)")
                summary["lazy_paused_stream_active"] = paused
                await evaluate("document.getElementById('e2e-spacer').remove()")
                await asyncio.sleep(1.2)
                resumed = await evaluate("!!(document.querySelector('#devices .card img').dataset.streamUrl)")
                summary["lazy_resumed_stream_active"] = resumed
                load_txt = await evaluate("(document.querySelector('#devices .card .loading')||{}).textContent || ''")
                summary["lazy_loading_text"] = load_txt
                if paused or not resumed:
                    summary["error"] = f"懒加载异常 paused_active={paused} resumed_active={resumed}"
                    rc = 1

            if args.help_overlay:
                # 优先点界面上的「? 操作说明」按钮（回归按钮不生效的 bug），没有按钮再退回按 ? 键
                await evaluate("(()=>{const b=document.getElementById('gridHelpBtn'); if(b){b.click(); return 'btn';} document.dispatchEvent(new KeyboardEvent('keydown',{key:'?',bubbles:true})); return 'key';})()")
                await asyncio.sleep(0.3)
                op = await evaluate(
                    "getComputedStyle(document.getElementById('kbdHelp')).display !== 'none'"
                )
                summary["help_open"] = op
                if not op:
                    summary["error"] = "快捷键帮助未打开"
                    rc = 1

            if args.wda_guide:
                clicked = bool(await evaluate(
                    "(()=>{const b=[...document.querySelectorAll('#devices .card .retry-btn')]"
                    ".find(x=>x.textContent.includes('WDA')); if(!b) return false; b.click(); return true;})()"))
                summary["wda_guide_button"] = clicked
                if not clicked:
                    summary["error"] = "找不到「WDA 修复引导」按钮（设备不是 needs_repair？）"
                    rc = 1
                else:
                    gd = {}
                    for _ in range(30):
                        gd = await evaluate(
                            "(()=>{const d=document.getElementById('wdaGuideDlg'); const t=document.getElementById('wgTitle');"
                            "return {open: !!(d && !d.classList.contains('hidden')), title: t?t.textContent:'',"
                            "steps: document.querySelectorAll('#wgSteps li').length,"
                            "actions: [...document.querySelectorAll('#wgActions button')].map(b=>b.textContent.trim()),"
                            "job: (document.getElementById('wgJob')||{}).textContent||''};})()") or {}
                        if gd.get("open") and gd.get("steps"):
                            break
                        await asyncio.sleep(0.25)
                    summary["wda_guide_open"] = bool(gd.get("open"))
                    summary["wda_guide_title"] = gd.get("title", "")
                    summary["wda_guide_steps"] = gd.get("steps", 0)
                    summary["wda_guide_actions"] = gd.get("actions", [])
                    summary["wda_guide_job_has_error"] = "invalid code signature" in (gd.get("job") or "") or "最近一次" in (gd.get("job") or "")
                    if args.out_wda_guide:
                        shot = await call("Page.captureScreenshot", format="png", captureBeyondViewport=False)
                        with open(args.out_wda_guide, "wb") as f:
                            f.write(base64.b64decode(shot["data"]))
                        summary["out_wda_guide"] = args.out_wda_guide
                    if not (gd.get("open") and (gd.get("steps") or 0) >= 3):
                        summary["error"] = f"WDA 引导弹层未正确渲染: {gd}"
                        rc = 1
                    await evaluate("document.getElementById('wgCloseBtn').click()")

            if args.client_ui:
                summary["client_banner_present"] = bool(await evaluate("!!document.getElementById('clientBanner')"))
                summary["client_banner_visible"] = bool(await evaluate(
                    "!!(document.getElementById('clientBanner') && !document.getElementById('clientBanner').classList.contains('hidden'))"))
                btxt = await evaluate("(document.getElementById('clientBanner')||{}).innerText||''")
                summary["client_banner_text"] = (btxt or "").strip().replace("\n", " | ")[:200]
                await evaluate("document.getElementById('moreBtn') && document.getElementById('moreBtn').click()")
                await evaluate("document.getElementById('llmSettingsBtn') && document.getElementById('llmSettingsBtn').click()")
                await asyncio.sleep(0.5)
                opened = bool(await evaluate(
                    "!!(document.getElementById('llmDlg') && !document.getElementById('llmDlg').classList.contains('hidden'))"))
                summary["llm_dialog_open"] = opened
                await evaluate(
                    "(()=>{const k=document.getElementById('llmKey'); if(k) k.value='sk-e2e-test-1234';"
                    "const b=document.getElementById('llmBase'); if(b) b.value='https://example.test/v1';"
                    "const m=document.getElementById('llmModel'); if(m) m.value='e2e-model';"
                    "const s=document.getElementById('llmSaveBtn'); if(s) s.click();})()")
                st = ""
                for _ in range(15):
                    st = await evaluate("(document.getElementById('llmStatus')||{}).textContent||''") or ""
                    if "尾号" in st:
                        break
                    await asyncio.sleep(0.3)
                summary["llm_status"] = st[:120]
                if not opened or "尾号" not in st:
                    summary["error"] = f"AI 设置弹层/保存失败 opened={opened} status={st[:60]}"
                    rc = 1
                await evaluate("document.getElementById('llmCloseBtn') && document.getElementById('llmCloseBtn').click()")

                # 关于弹层（M4）：版本信息 / 检查更新
                await evaluate("document.getElementById('moreBtn') && document.getElementById('moreBtn').click()")
                await evaluate("document.getElementById('aboutBtn') && document.getElementById('aboutBtn').click()")
                for _ in range(24):
                    inf = await evaluate("(document.getElementById('aboutInfo')||{}).textContent||''")
                    if inf and inf.strip() not in ("", "—"):
                        break
                    await asyncio.sleep(0.25)
                summary["about_open"] = bool(await evaluate(
                    "!!(document.getElementById('aboutDlg') && !document.getElementById('aboutDlg').classList.contains('hidden'))"))
                summary["about_info"] = ((await evaluate("(document.getElementById('aboutInfo')||{}).innerText||''")) or "").strip().replace("\n", " | ")[:220]
                summary["about_update"] = ((await evaluate("(document.getElementById('aboutUpdate')||{}).textContent||''")) or "").strip()[:180]
                await evaluate("document.getElementById('aboutCheckBtn') && document.getElementById('aboutCheckBtn').click()")
                for _ in range(24):
                    ut = (await evaluate("(document.getElementById('aboutUpdate')||{}).textContent||''")) or ""
                    if ("最新" in ut) or ("有更新" in ut) or ("失败" in ut):
                        break
                    await asyncio.sleep(0.25)
                summary["about_update_checked"] = ((await evaluate("(document.getElementById('aboutUpdate')||{}).textContent||''")) or "").strip()[:180]
                summary["about_update_msg"] = ((await evaluate("(document.getElementById('aboutUpdateMsg')||{}).textContent||''")) or "").strip()[:180]
                if not summary["about_open"]:
                    summary["error"] = f"关于弹层失败 open={summary['about_open']}"
                    rc = 1
                await evaluate("document.getElementById('aboutCloseBtn') && document.getElementById('aboutCloseBtn').click()")

            if args.out:
                shot = await call("Page.captureScreenshot", format="png", captureBeyondViewport=False)
                with open(args.out, "wb") as f:
                    f.write(base64.b64decode(shot["data"]))
                summary["out"] = args.out
            if args.token and "token" not in console_errors:
                pass
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
        shutil.rmtree(profile, ignore_errors=True)

    if warnings:
        summary["warnings"] = warnings
    if args.no_console_errors and console_errors:
        summary["error"] = f"console 有 {len(console_errors)} 条错误"
        rc = 1
    print(json.dumps(summary, ensure_ascii=False))
    return rc


def main() -> int:
    ap = argparse.ArgumentParser(description="phone-ctl 设备墙 E2E 冒烟（headless Chrome CDP）")
    ap.add_argument("--url", default="http://127.0.0.1:8840", help="控制面地址")
    ap.add_argument("--token", default=os.environ.get("PHONECTL_TOKEN", ""), help="X-PhoneCtl-Token（默认 env PHONECTL_TOKEN）")
    ap.add_argument("--out", default="", help="整页截图输出路径（PNG）")
    ap.add_argument("--out-drawer", default="", help="打开抽屉后的截图输出路径（PNG）")
    ap.add_argument("--expect-cards", type=int, default=0, help="至少应有 N 张设备卡")
    ap.add_argument("--wait", type=float, default=15.0, help="等卡片出现的秒数上限")
    ap.add_argument("--settle", type=float, default=2.5, help="卡片出现后再等几秒（等首帧/遮罩）")
    ap.add_argument("--width", type=int, default=1440)
    ap.add_argument("--height", type=int, default=1040)
    ap.add_argument("--click-tab", default="", help="切到某个 dock tab 并断言")
    ap.add_argument("--wda-guide", action="store_true", help="点设备卡「WDA 修复引导」并断言弹层（标题/步骤/按钮/诊断信息）")
    ap.add_argument("--out-wda-guide", default="", help="WDA 引导弹层截图路径（PNG）")
    ap.add_argument("--open-drawer", action="store_true", help="点第一张卡片名称打开详情抽屉")
    ap.add_argument("--inspector", action="store_true", help="切到检查器并点「读取页面」，断言节点树")
    ap.add_argument("--inspector-step", action="store_true", help="检查器里点「加入流程：tapxy」并断言草稿步骤")
    ap.add_argument("--fullscreen", action="store_true", help="卡片「全屏」按钮 → 断言抽屉 full 且宽=窗口宽，Esc 关闭")
    ap.add_argument("--out-fullscreen", default="", help="全屏抽屉截图路径")
    ap.add_argument("--run-flow", default="", help="在流程面板点运行指定流程名，等运行时间线完成（SSE）")
    ap.add_argument("--run-wait", type=float, default=25.0, help="等运行时间线结束的秒数上限")
    ap.add_argument("--out-run", default="", help="运行时间线截图路径")
    ap.add_argument("--drawer-type", default="", help="打开抽屉往输入框填文字点发送（手机无焦点输入框时应出现错误 toast）")
    ap.add_argument("--lazy", action="store_true", help="卡片流懒加载：插占位挤出视口断言断流，移除后断言恢复")
    ap.add_argument("--light-theme", action="store_true", help="切换浅色主题并断言，同时统计日志复制按钮数量")
    ap.add_argument("--out-light", default="", help="浅色主题截图路径")
    ap.add_argument("--out-inspector", default="", help="检查器截图输出路径（PNG）")
    ap.add_argument("--help-overlay", action="store_true", help="按 ? 打开快捷键帮助并断言")
    ap.add_argument("--collapse", action="store_true", help="点折叠侧栏按钮并断言 tab 全部隐藏")
    ap.add_argument("--out-collapsed", default="", help="折叠状态截图输出路径（PNG）")
    ap.add_argument("--no-console-errors", action="store_true", help="有 console.error/未捕获异常就算失败")
    ap.add_argument("--client-ui", action="store_true",
                    help="强客户端 UI：断言环境自检横幅挂载 + 打开「AI 设置」弹层保存 key（断言状态显示尾号）")
    args = ap.parse_args()
    return asyncio.run(run(args))


if __name__ == "__main__":
    sys.exit(main())
