// dock.js — 右侧 tab dock：切换 + 折叠 + tab 持久化；触发 phonectl:show-tab 供其它模块响应。
const KEY_TAB = 'phonectl_dock_tab';
const KEY_COLLAPSED = 'phonectl_dock_collapsed';
const KEY_DOCK_W = 'phonectl_dock_w';
const DOCK_DEFAULT_W = 384;
const DOCK_MIN_W = 260;
const DOCK_MAX_W = 720;

function clampDockW(w) {
  const maxByWindow = Math.max(DOCK_MIN_W, window.innerWidth - 360);
  return Math.max(DOCK_MIN_W, Math.min(DOCK_MAX_W, maxByWindow, Math.round(w)));
}

/** 设置侧栏宽度（写 --dock-w）；persist=true 时存 localStorage。 */
export function setDockWidth(w, opts = {}) {
  const cw = clampDockW(w);
  document.documentElement.style.setProperty('--dock-w', cw + 'px');
  if (opts.persist !== false) localStorage.setItem(KEY_DOCK_W, String(cw));
  return cw;
}

/** 初始化左边缘拖动改宽：pointerdown + 移动 clamp，双击回到默认宽度。 */
export function initDockResizer() {
  const saved = Number(localStorage.getItem(KEY_DOCK_W) || 0);
  if (saved) setDockWidth(saved, { persist: false });
  const handle = document.getElementById('dockResizer');
  if (!handle) return;
  let dragging = false;
  const finish = (ev) => {
    if (!dragging) return;
    dragging = false;
    document.body.classList.remove('resizing-dock');
    setDockWidth(window.innerWidth - (ev && typeof ev.clientX === 'number' ? ev.clientX : window.innerWidth - DOCK_DEFAULT_W));
  };
  handle.addEventListener('pointerdown', (ev) => {
    if (window.innerWidth <= 1100) return;
    ev.preventDefault();
    dragging = true;
    document.body.classList.add('resizing-dock');
    try { handle.setPointerCapture(ev.pointerId); } catch (e) { /* 合成事件无 capture 也没关系 */ }
  });
  handle.addEventListener('dblclick', () => {
    localStorage.removeItem(KEY_DOCK_W);
    document.documentElement.style.removeProperty('--dock-w');
  });
  window.addEventListener('pointermove', (ev) => {
    if (!dragging) return;
    setDockWidth(window.innerWidth - ev.clientX, { persist: false });
  });
  window.addEventListener('pointerup', finish);
  window.addEventListener('pointercancel', finish);
  // 窗口变窄时把已存宽度夹回合法范围
  window.addEventListener('resize', () => {
    const cur = parseInt(getComputedStyle(document.documentElement).getPropertyValue('--dock-w'), 10);
    if (Number.isFinite(cur) && cur > 0) setDockWidth(cur, { persist: false });
  });
}

export function showTab(name, opts = {}) {
  const tabs = document.querySelectorAll('.dock-tabs [role="tab"]');
  const panels = document.querySelectorAll('.dock-panels .dock-panel');
  if (!tabs.length) return;
  let found = false;
  tabs.forEach((t) => {
    const on = t.dataset.tab === name;
    t.setAttribute('aria-selected', on ? 'true' : 'false');
    t.tabIndex = on ? 0 : -1;
    if (on) found = true;
  });
  if (!found) { name = tabs[0].dataset.tab; tabs[0].setAttribute('aria-selected', 'true'); }
  panels.forEach((p) => p.classList.toggle('active', p.dataset.panel === name));
  localStorage.setItem(KEY_TAB, name);
  if (!opts.silent) window.dispatchEvent(new CustomEvent('phonectl:tab-shown', { detail: name }));
}

export function setCollapsed(on) {
  const collapsed = !!on;
  document.body.classList.toggle('dock-collapsed', collapsed);
  localStorage.setItem(KEY_COLLAPSED, collapsed ? '1' : '0');
  const t = document.getElementById('dockToggle');
  if (t) {
    t.textContent = collapsed ? '⇤' : '⇥';
    t.title = collapsed ? '展开侧栏' : '折叠侧栏';
    t.setAttribute('aria-label', collapsed ? '展开侧栏' : '折叠侧栏');
    t.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
  }
}

export function initDock() {
  const tabs = Array.from(document.querySelectorAll('.dock-tabs [role="tab"]'));
  tabs.forEach((t, i) => {
    t.addEventListener('click', () => showTab(t.dataset.tab));
    t.addEventListener('keydown', (ev) => {
      if (ev.key !== 'ArrowRight' && ev.key !== 'ArrowLeft') return;
      ev.preventDefault();
      const next = (i + (ev.key === 'ArrowRight' ? 1 : tabs.length - 1)) % tabs.length;
      tabs[next].focus();
      showTab(tabs[next].dataset.tab);
    });
  });
  const toggle = document.getElementById('dockToggle');
  if (toggle) toggle.addEventListener('click', () => setCollapsed(!document.body.classList.contains('dock-collapsed')));
  if (localStorage.getItem(KEY_COLLAPSED) === '1') setCollapsed(true);
  initDockResizer();
  const saved = localStorage.getItem(KEY_TAB) || 'flows';
  const exists = tabs.some((t) => t.dataset.tab === saved);
  showTab(exists ? saved : tabs[0].dataset.tab, { silent: true });
}
