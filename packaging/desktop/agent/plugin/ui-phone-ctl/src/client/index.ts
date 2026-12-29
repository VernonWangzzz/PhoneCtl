/**
 * phone-ctl chat chrome / branding for the DSH web GUI.
 *
 * Keeps the native navigation (plugins / automation / workspaces) intact so no
 * functionality disappears; adds a PhoneCtl brand block (logo + title) in the
 * sidebar, renames the phone-ctl preset & hero copy, replaces the composer
 * placeholder, hides the preview notice once, and shows a small device strip.
 *
 * Pure DOM plugin: no React/slot dependencies, pinned to upstream 0.4.0-alpha.1
 * class-name fragments (`[class*="..."]`).
 */
import type { Context } from '@deepseek-ai/cordis'

const TITLE = 'PhoneCtl Agent · 手机控制'
const PLACEHOLDER = '告诉我你想看或想操作手机的什么，例如：看看屏幕上是什么 / 打开设置进入关于手机'
const CSS = `
  /* 原生品牌块由自有品牌替换（保留 button 的可点击区域/新建会话行为） */
  [class*="brandIdentity"] > :not(#phonectl-brand) { display: none !important; }
  #phonectl-brand {
    display: inline-flex; align-items: center; gap: 9px; min-width: 0;
    color: var(--dsw-alias-text-primary, currentColor);
  }
  #phonectl-brand .pc-copy { display: flex; flex-direction: column; line-height: 1.15; min-width: 0; }
  #phonectl-brand .pc-name { font-weight: 650; font-size: 13px; letter-spacing: .2px; white-space: nowrap; }
  #phonectl-brand .pc-sub { font-size: 10.5px; opacity: .62; white-space: nowrap; }
  .pc-logo {
    width: 26px; height: 26px; border-radius: 8px; flex: none;
    display: inline-flex; align-items: center; justify-content: center;
    background: linear-gradient(135deg, #3b82f6 0%, #6366f1 100%);
    color: #fff; box-shadow: 0 2px 6px rgba(59,130,246,.35);
  }
  .pc-hero-logo { width: 30px; height: 30px; border-radius: 9px; margin-right: 8px; vertical-align: middle; }
  .pc-rail-logo { width: 24px; height: 24px; border-radius: 7px; }
  [class*="logoRow"]:has(#phonectl-brand) { padding-top: 2px; }
  #phonectl-device-strip {
    position: fixed; right: 16px; bottom: 16px; z-index: 9999;
    display: flex; gap: 8px; align-items: center;
    padding: 6px 12px; border-radius: 999px;
    background: rgba(20, 24, 33, .92); color: #e8eaf0;
    font: 12px/1.4 -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif;
    box-shadow: 0 4px 16px rgba(0,0,0,.25); border: 1px solid rgba(255,255,255,.12);
    pointer-events: none;
  }
  #phonectl-device-strip .dot { width: 7px; height: 7px; border-radius: 50%; background: #3ddc84; display: inline-block; margin-right: 4px; }
  /* 去掉手机控制场景用不上的入口/区块 */
  [data-phonectl-hidden="1"] { display: none !important; }
  nav[class*="panelList"] { display: none !important; }             /* 插件 / 自动化任务 / 更多 */
  [class*="scrollRegion"] [class*="sectionLabel"] { display: none !important; }   /* 工作区标题文字（保留搜索/视图选项） */
  button[aria-label="添加工作区"] { display: none !important; }                     /* 添加工作区（无用） */
  [data-slot="sidebar.workspaces.directoryFlow"] { display: none !important; }
  [class*="groupSection"] > span:first-child { display: none !important; }         /* 工作区行（保留会话列表） */
  [data-slot="conversation.hero.workspace"] { display: none !important; }          /* 首屏工作区选择 */
  aside[class*="_panel"] { display: none !important; }                             /* 右侧会话面板（环境/工作区路径） */
  [data-slot="@deepseek-ai/dsh-client-ui-session-panel"] { display: none !important; } /* 面板开关按钮 */
  [data-plugin="@deepseek-ai/dsh-client-ui-session-panel"] { display: none !important; }
  [data-plugin="@deepseek-ai/dsh-client-ui-sidebar-right"] { display: none !important; } /* 右侧 dock / 打开右侧边栏 */
  button[aria-label="选择工作区"] { display: none !important; }                     /* 首屏工作区文件夹按钮 */
  button[aria-label="好的回答"], button[aria-label="有问题的回答"], button[aria-label="取消标记"] { display: none !important; } /* 消息赞踩（反馈） */
`

/** 重命名而非隐藏：保留原生布局/功能，只换产品文案。 */
const RENAME = new Map<string, string>([
  ['phone-ctl', '手机控制'],
  ['探索未至之境', 'PhoneCtl 手机控制'],
  ['预览版', '说一句话，帮你操作手机'],
  ['工作区内修改', '设备可控'],
  ['描述你想要构建的内容, / 调用指令, @ 文件或对话', '告诉我你想看或想操作手机的什么，例如：看看屏幕上是什么'],
  ['描述你想要构建的内容，/ 调用指令，@ 文件或对话', '告诉我你想看或想操作手机的什么，例如：看看屏幕上是什么'],
  ['发消息或创建任务, / 调用指令, @ 文件或对话', '告诉我你想看或想操作手机的什么，例如：看看屏幕上是什么'],
  ['发消息或创建任务，/ 调用指令，@ 文件或对话', '告诉我你想看或想操作手机的什么，例如：看看屏幕上是什么'],
])

const LOGO_SVG = `<svg width="16" height="16" viewBox="0 0 24 24" fill="none">
  <rect x="6.5" y="3" width="11" height="18" rx="2.8" stroke="currentColor" stroke-width="1.7"/>
  <path d="M9.6 8.2h4.8M9.6 11.4h4.8" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/>
  <circle cx="12" cy="17.4" r="1.05" fill="currentColor"/>
</svg>`

/** 与设备墙同一个 PhoneCtl logo，作为标签页 favicon（覆盖 DSH 默认鲸鱼图标）。 */
const FAVICON_SVG = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#3b82f6"/><stop offset="1" stop-color="#6366f1"/></linearGradient></defs><rect width="24" height="24" rx="6" fill="url(#g)"/><rect x="6.5" y="3" width="11" height="18" rx="2.8" fill="none" stroke="#ffffff" stroke-width="1.7"/><path d="M9.6 8.2h4.8M9.6 11.4h4.8" stroke="#ffffff" stroke-width="1.4" stroke-linecap="round"/><circle cx="12" cy="17.4" r="1.05" fill="#ffffff"/></svg>`
const FAVICON_HREF = `data:image/svg+xml,${encodeURIComponent(FAVICON_SVG)}`

function installFavicon(): void {
  const links = Array.from(document.head.querySelectorAll<HTMLLinkElement>('link[rel~="icon"], link[rel="apple-touch-icon"]'))
  if (links.length === 1 && links[0].dataset.phonectl === '1' && links[0].href === FAVICON_HREF) return
  for (const l of links) l.remove()
  const link = document.createElement('link')
  link.rel = 'icon'
  link.type = 'image/svg+xml'
  link.href = FAVICON_HREF
  link.dataset.phonectl = '1'
  document.head.appendChild(link)
}

const BRAND_HTML = `
  <span class="pc-logo" aria-hidden="true">${LOGO_SVG}</span>
  <span class="pc-copy"><span class="pc-name">PhoneCtl Agent</span><span class="pc-sub">手机控制 · 对话即操作</span></span>
`

const HERO_LOGO_HTML = `<span class="pc-logo pc-hero-logo" aria-hidden="true">${LOGO_SVG}</span>`

function installBrand(): void {
  const identity = document.querySelector<HTMLElement>('[class*="brandIdentity"]')
  if (!identity || identity.querySelector('#phonectl-brand')) return
  const brand = document.createElement('span')
  brand.id = 'phonectl-brand'
  brand.innerHTML = BRAND_HTML
  identity.appendChild(brand)
}

/** 把新会话首屏标题旁的 DeepSeek 鲸鱼图标（conversation.hero.brand.mark）换成 PhoneCtl 手机图标。 */
function replaceHeroMark(): void {
  const slot = document.querySelector('[data-slot="conversation.hero.brand.mark"]')
  if (!slot || slot.hasAttribute('data-phonectl-hero')) return
  const svg = slot.querySelector('svg')
  if (!svg) return
  slot.setAttribute('data-phonectl-hero', '1')
  const tpl = document.createElement('template')
  tpl.innerHTML = HERO_LOGO_HTML.trim()
  const logo = tpl.content.firstElementChild
  if (logo) svg.replaceWith(logo)
}

/** 侧边栏收起成图标栏（rail）时，顶部是 `sidebar.brand.mark` 槽位的默认鲸鱼图标 → 换成 PhoneCtl 手机图标。 */
function replaceRailMark(): void {
  const rail = document.querySelector<HTMLElement>('[class*="railMark"]')
  if (!rail || rail.querySelector('.pc-rail-logo')) return
  const svg = rail.querySelector('svg')
  if (!svg) return
  const el = document.createElement('span')
  el.className = 'pc-logo pc-rail-logo'
  el.setAttribute('aria-hidden', 'true')
  el.innerHTML = LOGO_SVG
  svg.replaceWith(el)
}

// 注意：不能隐藏「更多」——那是 DSH 的 settings.launcher / 账号菜单入口（更多 → 设置 → 模型 / API Key）；
// 只隐藏反馈类入口。
const HIDE_CLICKABLE_TEXTS = new Set(['设备可控', '反馈', '意见反馈', '登录', '退出登录'])
const HIDE_LEAF_TEXTS = new Set(['默认工作区'])

function hideClickable(node: Text): void {
  const el = node.parentElement
  if (!el || el.closest('#phonectl-device-strip')) return
  let target: HTMLElement | null = el
  for (let i = 0; i < 5 && target && target.parentElement; i++) {
    const role = target.getAttribute('role')
    if (target.tagName === 'BUTTON' || target.tagName === 'A' || role === 'button' || role === 'menuitem' || role === 'option') break
    target = target.parentElement
  }
  if (target && !target.closest('#phonectl-device-strip')) target.setAttribute('data-phonectl-hidden', '1')
}

function renameAndTweak(root: ParentNode): void {
  const walker = document.createTreeWalker(root as Node, NodeFilter.SHOW_TEXT)
  const nodes: Text[] = []
  let n: Node | null
  while ((n = walker.nextNode())) nodes.push(n as Text)
  for (const t of nodes) {
    const text = (t.textContent || '').trim()
    if (!text) continue
    const next = RENAME.get(text)
    if (next !== undefined) {
      t.textContent = next
      continue
    }
    if (HIDE_LEAF_TEXTS.has(text)) {
      t.parentElement?.setAttribute('data-phonectl-hidden', '1')
      continue
    }
    if (HIDE_CLICKABLE_TEXTS.has(text)) hideClickable(t)
  }
  document.querySelectorAll<HTMLElement>('[data-composer-input="true"]').forEach((el) => {
    if (el.getAttribute('data-placeholder') !== PLACEHOLDER) el.setAttribute('data-placeholder', PLACEHOLDER)
  })
}

function dismissPreviewNotice(): void {
  try {
    if (sessionStorage.getItem('phonectl-preview-dismissed') === '1') return
  } catch {
    /* ignore */
  }
  const btn = [...document.querySelectorAll('button')].find((b) => (b.textContent || '').trim() === '继续')
  if (btn && document.body.innerText.includes('预览版说明')) {
    btn.click()
    try { sessionStorage.setItem('phonectl-preview-dismissed', '1') } catch { /* ignore */ }
  }
}

function updateDeviceStrip(): void {
  const id = 'phonectl-device-strip'
  if (document.getElementById(id)) return
  const el = document.createElement('div')
  el.id = id
  el.innerHTML = '<span class="dot"></span><span class="label">PhoneCtl 手机控制</span>'
  document.body.appendChild(el)
}

export function apply(ctx: Context): void {
  ctx.effect(() => {
    const style = document.createElement('style')
    style.setAttribute('data-phonectl', '1')
    style.textContent = CSS
    document.head.appendChild(style)

    let scheduled = false
    const run = (): void => {
      scheduled = false
      if (document.title !== TITLE) document.title = TITLE
      installBrand()
      renameAndTweak(document.body)
      replaceHeroMark()
      replaceRailMark()
      installFavicon()
      dismissPreviewNotice()
      updateDeviceStrip()
    }
    const schedule = (): void => {
      if (scheduled) return
      scheduled = true
      requestAnimationFrame(run)
    }
    const observer = new MutationObserver(schedule)
    observer.observe(document.documentElement, {
      childList: true, subtree: true, characterData: true,
      attributes: true, attributeFilter: ['data-placeholder'],
    })
    run()

    return () => {
      observer.disconnect()
      style.remove()
      document.head.querySelectorAll('link[data-phonectl="1"]').forEach((l) => l.remove())
      document.getElementById('phonectl-brand')?.remove()
      document.getElementById('phonectl-device-strip')?.remove()
    }
  })
}
