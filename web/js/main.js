// main.js — 启动：绑定顶栏控件，初始化各面板，可见性感知轮询。
import { $, api, getToken, hasToken, setToken, say, toast } from './api.js';
import { store, deviceName } from './store.js';
import { icon } from './icons.js';
import * as devices from './devices.js';
import * as flows from './flows.js';
import * as scripts from './scripts.js';
import * as files from './files.js';
import * as schedules from './schedules.js';
import * as chat from './chat.js';
import * as inspector from './inspector.js';
import { initDock, showTab } from './dock.js';
import { initShortcuts, toggleHelp } from './shortcuts.js';
import { initClientBanner } from './client-banner.js';
import { initClientSettings } from './client-settings.js';
import { initClientAbout } from './client-about.js';
import { initWdaGuide } from './wda-guide.js';

/* ---------------- 顶栏：token / 连接 ---------------- */
function syncAgentLink() {
  const a = $('agentLink');
  if (a) a.href = '/agent/entry' + (getToken() ? '?token=' + encodeURIComponent(getToken()) : '');
}

function connectWithToken() {
  setToken($('token').value);
  syncAgentLink();
  if (!hasToken()) { say('请填写 token'); return; }
  say('已保存 token，正在连接…');
  refreshAll();
}

/* ---------------- 顶栏：分组 ---------------- */
function renderGroupOptions() {
  const sel = $('groupSel');
  if (!sel) return;
  const cur = sel.value;
  sel.innerHTML = '<option value="">分组…</option>' + Object.entries(store.savedGroups || {}).map(([name, ids]) =>
    `<option value="${escapeAttr(name)}">${name} (${(ids || []).length})</option>`).join('');
  if (cur && store.savedGroups[cur]) sel.value = cur;
}

function escapeAttr(s) {
  return String(s).replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;');
}

async function loadGroups() {
  try {
    const r = await api('/groups', { silent: true });
    store.savedGroups = r.groups || {};
    renderGroupOptions();
  } catch (_) { /* ignore */ }
}

function onGroupChange() {
  const name = $('groupSel').value;
  if (!name) return;
  const members = store.savedGroups[name] || [];
  store.selected.clear();
  for (const id of members) store.selected.add(id);
  devices.renderDevices();
  const missing = members.filter((id) => !document.getElementById('card-' + id));
  say(`分组「${name}」已勾选 ${store.selected.size} 台` + (missing.length ? `（${missing.length} 台离线）` : ''));
}

async function saveGroup() {
  const ids = Array.from(store.selected);
  if (!ids.length) { say('先勾选设备再保存分组'); return; }
  const name = (window.prompt('分组名称（字母/数字/中文，最多 32 字）', 'group1') || '').trim();
  if (!name) return;
  try {
    await api('/groups/' + encodeURIComponent(name), { method: 'PUT', body: JSON.stringify({ device_ids: ids }) });
    await loadGroups();
    $('groupSel').value = name;
    say(`分组「${name}」已保存（${ids.length} 台）`);
    toast(`分组「${name}」已保存`, 'ok');
  } catch (e) { say('保存分组失败: ' + e.message); }
}

/* ---------------- 主题 ---------------- */
function applyTheme() {
  const t = localStorage.getItem('phonectl_theme') || '';
  if (t) document.documentElement.dataset.theme = t; else document.documentElement.removeAttribute('data-theme');
}
function toggleTheme() {
  const cur = document.documentElement.dataset.theme === 'light' ? '' : 'light';
  localStorage.setItem('phonectl_theme', cur);
  applyTheme();
}

/* ---------------- 刷新与轮询 ---------------- */
function refreshAll() {
  if (!hasToken()) return;
  devices.loadDevices();
  flows.loadFlows();
  scripts.loadAgents();
  loadGroups();
  schedules.loadSchedules();
}

/* ---------------- 前端热更新提示（轮询 /web/rev） ---------------- */
let webRev = null;
async function checkWebRev() {
  try {
    const r = await api('/web/rev', { silent: true });
    const rev = r && r.rev;
    if (!rev) return;
    if (!webRev) { webRev = rev; return; }
    if (rev !== webRev) {
      const bar = $('updateBar');
      if (bar) bar.classList.remove('hidden');
    }
  } catch (e) { /* ignore */ }
}
function initWebRevWatch() {
  checkWebRev();
  setInterval(() => { if (document.visibilityState !== 'hidden') checkWebRev(); }, 8000);
  const b = $('updateBtn');
  if (b) b.addEventListener('click', () => location.reload());
}

function startPolling() {
  // 页面隐藏时暂停轮询（省 WDA/adb 调用与带宽），回到前台立即补一次
  setInterval(() => {
    if (hasToken() && document.visibilityState !== 'hidden') devices.loadDevices();
  }, 3000);
  setInterval(() => {
    if (hasToken() && document.visibilityState !== 'hidden') scripts.loadAgents();
  }, 8000);
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible' && hasToken()) {
      devices.loadDevices();
      scripts.loadAgents();
    }
  });
}

/* ---------------- 日志复制按钮 ---------------- */
function addLogCopyButtons() {
  document.querySelectorAll('pre[id]').forEach((pre) => {
    if (!/(Log|Props)$/.test(pre.id)) return;
    if (pre.previousElementSibling && pre.previousElementSibling.classList.contains('log-tools')) return;
    const bar = document.createElement('div');
    bar.className = 'log-tools';
    const b = document.createElement('button');
    b.className = 'btn sm ghost';
    b.type = 'button';
    b.textContent = '复制';
    b.title = '复制到剪贴板';
    b.addEventListener('click', () => {
      const text = pre.textContent || '';
      if (!text) { toast('日志为空', 'info'); return; }
      navigator.clipboard?.writeText(text).then(() => toast('已复制日志', 'ok'), () => toast('复制失败（浏览器不允许剪贴板）', 'warn'));
    });
    bar.appendChild(b);
    pre.parentNode.insertBefore(bar, pre);
  });
}

/* ---------------- 启动 ---------------- */
function boot() {
  applyTheme();
  const logo = $('brandLogo');
  if (logo) logo.innerHTML = icon('logo', 16);
  $('token').value = getToken();
  const so = $('showOffline');
  if (so) so.checked = store.showOffline;
  syncAgentLink();

  // 顶栏按钮
  const bind = (id, ev, fn) => { const b = $(id); if (b) b.addEventListener(ev, fn); };
  bind('tokenConnectBtn', 'click', connectWithToken);
  bind('refreshBtn', 'click', () => { devices.loadDevices(); devices.loadPumps(); });
  bind('saveGroupBtn', 'click', saveGroup);
  bind('recBtn', 'click', flows.toggleRecord);
  bind('selectAllBtn', 'click', () => devices.selectAll(true));
  bind('clearSelBtn', 'click', () => devices.clearSelection());
  bind('kbdHelpBtn', 'click', () => toggleHelp());
  bind('themeBtn', 'click', () => { toggleTheme(); $('moreMenu')?.classList.add('hidden'); });
  // gridHelpBtn / kbdHelpClose 是 label(for=helpToggle)：原生切换，不需要 JS 绑定
  $('groupSel')?.addEventListener('change', onGroupChange);
  $('syncMode')?.addEventListener('change', () => devices.syncInfo());
  $('devSearch')?.addEventListener('input', (ev) => { store.search = ev.target.value || ''; devices.renderDevices(); });
  $('showOffline')?.addEventListener('change', (ev) => {
    store.showOffline = !!ev.target.checked;
    localStorage.setItem('phonectl_show_offline', store.showOffline ? '1' : '0');
    devices.renderDevices();
    inspector.syncInspectorDevices();
  });
  $('token')?.addEventListener('keydown', (ev) => { if (ev.key === 'Enter') connectWithToken(); });

  // 更多菜单：点开/点外关闭
  const moreBtn = $('moreBtn');
  const moreMenu = $('moreMenu');
  if (moreBtn && moreMenu) {
    moreBtn.addEventListener('click', (ev) => { ev.stopPropagation(); moreMenu.classList.toggle('hidden'); });
    moreMenu.addEventListener('click', (ev) => ev.stopPropagation());
    document.addEventListener('click', () => moreMenu.classList.add('hidden'));
  }

  // 模块初始化
  initDock();
  initShortcuts();
  flows.initFlows();
  scripts.initScripts();
  files.initFiles();
  schedules.initSchedules();
  chat.initChat();
  inspector.initInspector();
  addLogCopyButtons();
  initClientBanner();
  initClientSettings();
  initClientAbout();
  initWdaGuide();

  // 事件总线：显示某个 tab / dock 切 tab
  window.addEventListener('phonectl:show-tab', (ev) => {
    const tab = ev.detail && ev.detail.tab;
    if (tab) showTab(tab);
  });
  window.addEventListener('phonectl:tab-shown', (ev) => {
    if (ev.detail === 'inspector') inspector.syncInspectorDevices(store.current);
  });

  if (hasToken()) refreshAll(); else say('请点右上「⋯」填写 token');
  startPolling();
  initWebRevWatch();
}

if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
else boot();
