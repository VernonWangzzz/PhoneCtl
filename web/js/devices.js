// devices.js — 设备宫格：拉取设备、渲染卡片、MJPEG 流、手势（点按/滑动/同步）、指标角标、单台操作。
import { $, api, escHtml, getToken, say, toast } from './api.js';
import { store, deviceName, visibleDevices } from './store.js';
import { icon } from './icons.js';
import { openDevice } from './device-panel.js';
import { refreshRec } from './flows.js';
import { pressButton, screenshotDevice, retryDevice, editAlias } from './actions.js';
import { openWdaGuide } from './wda-guide.js';

const el = (id) => document.getElementById(id);

export function stateLabel(s) {
  return ({
    ready: '就绪', busy: '运行中', locked: '已锁屏（请解锁并保持亮屏）',
    offline: '离线', needs_repair: '需修复（WDA）',
  }[s] || s);
}

function driverLabel(d) {
  const m = d.meta || {};
  if (m.hid) return 'HID';
  if (m.coredevice) return 'CoreDevice';
  if (m.remote || m.agent_id) return 'Agent';
  if (d.platform === 'ios') return 'WDA';
  if (d.platform === 'android') return 'ADB';
  if (d.platform === 'pc') return 'PC';
  if (d.platform === 'web') return 'CDP';
  return d.platform || 'driver';
}

/* ---------------- 连接状态 pill ---------------- */
function setConn(ok, text) {
  const elc = el('connState');
  if (!elc) return;
  elc.className = 'pill ' + (ok ? 'ok' : 'err');
  elc.querySelector('.dot').style.background = ok ? 'var(--ok)' : 'var(--err)';
  elc.querySelector('span').textContent = text || (ok ? '已连接' : '未连接');
}

/* ---------------- 拉设备 / 拉流指标 ---------------- */
let inflight = null;
export async function loadDevices() {
  if (inflight) return inflight;
  inflight = (async () => {
    try {
      const d = await api('/devices', { silent: true });
      store.devices = Array.isArray(d) ? d : (d.devices || []);
      store.devicesLoaded = true;
      window.dispatchEvent(new CustomEvent('phonectl:devices-loaded'));
      const online = store.devices.filter((x) => x.state !== 'offline').length;
      const off = store.devices.length - online;
      const cnt = `${online} 台在线` + (off ? `（${off} 台离线）` : '');
      const h = $('hint');
      if (h && (!h.textContent || /^\d+ 台设备/.test(h.textContent) || /^\d+ 台在线/.test(h.textContent))) h.textContent = cnt;
      for (const x of store.devices) store.stateById[x.id] = x.state;
      if (!store.current && store.devices[0]) store.current = store.devices[0].id;
      setConn(true, '已连接');
      renderDevices();
      loadPumps();
    } catch (e) {
      setConn(false, e.status === 401 ? 'token 无效' : '连接失败');
      say('错误: ' + e.message);
    }
  })();
  try { await inflight; } finally { inflight = null; }
}

export async function loadPumps() {
  try {
    const p = await api('/debug/pumps', { silent: true });
    store.pumps = p || {};
    for (const id of Object.keys(store.pumps)) updateMetrics(id);
  } catch (e) { /* 非关键路径，忽略 */ }
}

function updateMetrics(id) {
  const box = document.getElementById('met-' + id);
  if (!box) return;
  const p = store.pumps[id];
  if (!p) { box.textContent = ''; box.classList.remove('err'); return; }
  if (p.error) { box.textContent = '流异常'; box.classList.add('err'); box.title = String(p.error); return; }
  const fps = p.interval ? Math.round(1 / p.interval) : 0;
  const kb = p.latest_len ? Math.round(p.latest_len / 1024) + 'KB' : '';
  box.textContent = `${fps}fps${kb ? ' · ' + kb : ''}`;
  box.classList.remove('err');
  box.title = `frames=${p.frames} subs=${p.subs} version=${p.version}`;
}

/* ---------------- 渲染 ---------------- */
export function renderDevices() {
  const grid = $('devices');
  const visible = visibleDevices();
  const visibleIds = new Set(visible.map((d) => d.id));
  for (const child of Array.from(grid.children)) {
    if (child.classList.contains('card')) {
      if (!visibleIds.has(child.id.slice(5))) { cleanupCard(child.id.slice(5)); child.remove(); }
    } else {
      child.remove(); // 空态占位
    }
  }
  if (!visible.length) {
    const empty = document.createElement('div');
    empty.className = 'empty muted';
    empty.textContent = store.devices.length
      ? (store.search ? '没有匹配的设备' : '无在线设备（勾选「显示离线」可查看已断开设备）')
      : '无设备';
    grid.appendChild(empty);
    syncInfo();
    return;
  }
  for (const d of visible) {
    ensureCard(d);
    updateCard(d);
  }
  syncInfo();
}

function ensureCard(d) {
  let card = document.getElementById('card-' + d.id);
  if (card) return card;
  card = document.createElement('div');
  card.className = 'card';
  card.id = 'card-' + d.id;
  card.dataset.platform = d.platform || '';
  card.innerHTML = `
    <div class="head">
      <input type="checkbox" class="sel" aria-label="选择设备" title="勾选用于同步 / 群控（Shift 可连选）">
      <span class="pico">${icon('device', 14)}</span>
      <b class="name"></b>
      <span class="pill state" id="badge-${escHtml(d.id)}" data-state=""></span>
      <span class="pill drv"></span>
      <button class="btn icon ghost more" title="更多操作" aria-label="更多操作">${icon('more', 16)}</button>
    </div>
    <div class="shot" id="shot-${escHtml(d.id)}">
      <img id="img-${escHtml(d.id)}" alt="" draggable="false">
      <div class="loading" id="load-${escHtml(d.id)}">正在连流…</div>
      <div class="overlay hidden" id="ovl-${escHtml(d.id)}"></div>
      <div class="metrics" id="met-${escHtml(d.id)}"></div>
      <div class="card-menu hidden" id="menu-${escHtml(d.id)}">
        <button data-act="rename">${icon('edit', 14)} 改名 / 别名</button>
        <button data-act="inspect">${icon('inspect', 14)} 检查器</button>
        <button data-act="full">${icon('expand', 14)} 全屏画面</button>
        <button data-act="wda-guide">${icon('inspect', 14)} WDA 修复引导</button>
        <button data-act="repair">${icon('refresh', 14)} 修复连接</button>
        <button data-act="copy-id">${icon('copy', 14)} 复制设备 ID</button>
      </div>
    </div>
    <div class="devbar">
      <button data-act="home" title="Home">${icon('home', 16)}</button>
      <button data-act="back" title="Back">${icon('back', 16)}</button>
      <button data-act="type" title="输入文字">${icon('keyboard', 16)}</button>
      <button data-act="shot" title="截图">${icon('camera', 16)}</button>
      <button data-act="full" title="全屏">${icon('expand', 16)}</button>
    </div>`;
  $('devices').appendChild(card);
  wireCard(card, d.id);
  bindImg(d.id);
  return card;
}

function wireCard(card, id) {
  // 勾选（Shift 连选：从上次点击的设备连到当前设备）
  const selBox = card.querySelector('.sel');
  selBox.addEventListener('click', (ev) => {
    if (!ev.shiftKey) { lastPickedId = id; return; }
    ev.preventDefault();
    rangeSelectTo(id);
  });
  selBox.addEventListener('change', (ev) => toggleSel(id, ev.target.checked));
  // 名称 → 打开详情抽屉；双击 → 改名
  const name = card.querySelector('.name');
  name.addEventListener('click', () => { store.current = id; openDevice(id); });
  name.addEventListener('dblclick', (ev) => { ev.preventDefault(); editAlias(id); });
  // 更多菜单
  const more = card.querySelector('.more');
  const menu = document.getElementById('menu-' + id);
  more.addEventListener('click', (ev) => {
    ev.stopPropagation();
    closeAllMenus();
    menu.classList.toggle('hidden');
  });
  menu.querySelectorAll('button').forEach((b) => {
    b.addEventListener('click', (ev) => {
      ev.stopPropagation();
      menu.classList.add('hidden');
      const act = b.dataset.act;
      if (act === 'rename') editAlias(id);
      else if (act === 'inspect') openInspectorFor(id);
      else if (act === 'full') openDevice(id, { full: true });
      else if (act === 'repair') retryDevice(id);
      else if (act === 'wda-guide') openWdaGuide(id);
      else if (act === 'copy-id') {
        navigator.clipboard?.writeText(id).then(() => toast('已复制设备 ID', 'ok'), () => toast('复制失败（浏览器不允许剪贴板）', 'warn'));
      }
    });
  });
  // 底部操作条
  card.querySelectorAll('.devbar button').forEach((b) => {
    b.addEventListener('click', (ev) => {
      ev.stopPropagation();
      const act = b.dataset.act;
      if (act === 'home' || act === 'back') pressButton(id, act);
      else if (act === 'type') openDevice(id, { focusType: true });
      else if (act === 'shot') screenshotDevice(id);
      else if (act === 'full') openDevice(id, { full: true });
    });
  });
}

// 点空白处收起所有卡片菜单（只注册一次）
if (typeof document !== 'undefined') {
  document.addEventListener('click', () => closeAllMenus());
}
function closeAllMenus() {
  document.querySelectorAll('.card-menu').forEach((m) => m.classList.add('hidden'));
}
function openInspectorFor(id) {
  store.current = id;
  window.dispatchEvent(new CustomEvent('phonectl:show-tab', { detail: { tab: 'inspector', device: id } }));
}

function updateCard(d) {
  const card = document.getElementById('card-' + d.id);
  if (!card) return;
  const badge = document.getElementById('badge-' + d.id);
  const isHid = !!(d.meta && d.meta.hid);
  const isCd = !!(d.meta && d.meta.coredevice);
  badge.textContent = stateLabel(d.state);
  badge.dataset.state = d.state || '';
  badge.className = 'pill state';
  badge.title = isHid ? 'HID 驱动：无节点树，仅 OCR/图色定位'
    : (isCd ? 'CoreDevice 兜底（无 WDA/签名）；无节点树，仅 OCR/图色定位' : (d.state || ''));
  const drv = card.querySelector('.pill.drv');
  if (drv) {
    drv.textContent = driverLabel(d);
    const tun = d.meta && d.meta.transport ? ` · ${d.meta.transport}` : '';
    drv.title = `驱动 ${driverLabel(d)}${tun}`;
  }
  card.classList.toggle('on', store.selected.has(d.id));
  card.querySelector('.sel').checked = store.selected.has(d.id);
  const titleEl = card.querySelector('.name');
  titleEl.textContent = deviceName(d);
  titleEl.title = (d.name || d.id) + (d.alias ? ' · ' + d.id : '') + '（单击详情 · 双击编辑别名）';

  const stateMsg = {
    locked: '已锁屏：请解锁并保持亮屏',
    offline: '离线（等待连接）',
    needs_repair: 'WDA 需修复',
  }[d.state];
  if (stateMsg) setOverlay(d.id, stateMsg);
  updateMetrics(d.id);

  if (d.state === 'locked') {
    const shot = document.getElementById('shot-' + d.id);
    shot.title = '已锁屏：解锁手机并保持亮屏（设置→显示与亮度→自动锁定→永不），再点「我已解锁，重试」';
    if (!document.getElementById('retry-' + d.id)) {
      const b = document.createElement('button');
      b.id = 'retry-' + d.id;
      b.className = 'btn ghost sm retry-btn';
      b.textContent = '我已解锁，重试';
      b.onclick = (ev) => { ev.stopPropagation(); retryDevice(d.id); };
      shot.appendChild(b);
    }
  } else {
    const old = document.getElementById('retry-' + d.id);
    if (old) old.remove();
  }

  // WDA 需修复：卡片上直接给「WDA 修复引导」按钮（打开诊断弹层）
  const gid = 'wda-guide-' + d.id;
  if (d.state === 'needs_repair') {
    const shot = document.getElementById('shot-' + d.id);
    if (shot && !document.getElementById(gid)) {
      shot.title = 'WDA 不可用：点「WDA 修复引导」按步骤处理（解锁并保持亮屏 / 在 iPhone 信任开发者证书 / 重建 WDA）';
      const b = document.createElement('button');
      b.id = gid;
      b.className = 'btn ghost sm retry-btn';
      b.textContent = 'WDA 修复引导';
      b.onclick = (ev) => { ev.stopPropagation(); openWdaGuide(d.id); };
      shot.appendChild(b);
    }
  } else {
    const og = document.getElementById(gid);
    if (og) og.remove();
  }
}

export function setOverlay(id, text) {
  const o = document.getElementById('ovl-' + id);
  if (!o) return;
  if (text) { o.textContent = text; o.classList.remove('hidden'); }
  else { o.classList.add('hidden'); o.textContent = ''; }
}

export function syncInfo() {
  const elx = $('syncInfo');
  if (elx) elx.textContent = store.selected.size ? `已勾选 ${store.selected.size} 台` : '';
  const clear = $('clearSelBtn');
  if (clear) clear.classList.toggle('hidden', !store.selected.size);
}

/* ---------------- 选择 ---------------- */
let lastPickedId = null;

function rangeSelectTo(id) {
  const ids = visibleDevices().map((d) => d.id);
  const a = ids.indexOf(lastPickedId), b = ids.indexOf(id);
  if (a < 0 || b < 0) {
    lastPickedId = id;
    toggleSel(id, !store.selected.has(id));
    return;
  }
  const [lo, hi] = a <= b ? [a, b] : [b, a];
  const want = !store.selected.has(id);
  for (let i = lo; i <= hi; i++) {
    if (want) store.selected.add(ids[i]); else store.selected.delete(ids[i]);
  }
  lastPickedId = id;
  renderDevices();
}

export function toggleSel(id, on) {
  if (on) store.selected.add(id); else store.selected.delete(id);
  renderDevices();
}

export function selectAll(on) {
  store.selected.clear();
  if (on) visibleDevices().forEach((d) => store.selected.add(d.id));
  renderDevices();
}

export function clearSelection() {
  store.selected.clear();
  renderDevices();
}

/* ---------------- 流与手势（卡片懒加载：不在可视区就断流，滚回来再连） ---------------- */
let cardObserver = null;

function ensureObserver() {
  if (cardObserver || typeof IntersectionObserver === 'undefined') return cardObserver;
  cardObserver = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      const id = entry.target.id.slice(5);
      if (entry.isIntersecting) startStream(id);
      else stopStream(id);
    }
  }, { root: null, rootMargin: '300px 0px', threshold: 0.01 });
  return cardObserver;
}

function cleanupCard(id) {
  const card = document.getElementById('card-' + id);
  if (card && cardObserver) cardObserver.unobserve(card);
  stopStream(id);
}

export function stopStream(id) {
  const img = document.getElementById('img-' + id);
  if (!img) return;
  clearTimeout(img._loadTimer);
  img.dataset.streamUrl = '';
  img.removeAttribute('src'); // 断开 MJPEG 订阅（onerror 见 data-streamUrl 为空会直接忽略）
  const load = document.getElementById('load-' + id);
  if (load) { load.textContent = '已暂停（滚回可视区自动恢复）'; load.classList.remove('hidden'); }
}

export function startStream(id) {
  const img = document.getElementById('img-' + id);
  if (!img) return;
  const load = document.getElementById('load-' + id);
  if (load) {
    load.textContent = '正在连流…';
    load.classList.remove('hidden');
    delete load.dataset.err;
  }
  const url = `/devices/${encodeURIComponent(id)}/stream?token=${encodeURIComponent(getToken())}&t=${Date.now()}`;
  img.dataset.streamUrl = url;
  img.src = url;
  // 浏览器对 multipart 流的 onload 触发时机不一致（headless Chrome 实测不触发）；
  // 4s 后若没有 error 且请求没被换掉，就认为流已建立，收起 loading，避免永久盖住画面。
  clearTimeout(img._loadTimer);
  img._loadTimer = setTimeout(() => {
    if (img.dataset.streamUrl === url && load && !load.dataset.err) load.classList.add('hidden');
  }, 4000);
}

export function bindImg(id) {
  const img = document.getElementById('img-' + id);
  if (!img) return;
  img.onload = () => {
    const load = document.getElementById('load-' + id);
    if (load) { load.classList.add('hidden'); delete load.dataset.err; }
    const st = store.stateById[id];
    if (!st || st === 'ready') setOverlay(id, '');
  };
  img.onerror = () => {
    if (!img.dataset.streamUrl) return; // 懒加载暂停时移除 src 不算断流错误
    const load = document.getElementById('load-' + id);
    if (load) { load.classList.add('hidden'); load.dataset.err = '1'; }
    const st = store.stateById[id];
    setOverlay(id, (st && st !== 'ready') ? stateLabel(st) : '暂无画面，重试中…');
    setTimeout(() => startStream(id), 2500);
  };
  let start = null;
  img.style.touchAction = 'none';
  img.draggable = false;
  img.addEventListener('pointerdown', (ev) => {
    ev.preventDefault();
    start = { clientX: ev.clientX, clientY: ev.clientY, t: Date.now() };
    try { img.setPointerCapture(ev.pointerId); } catch (e) { /* ignore */ }
  });
  img.addEventListener('pointerup', (ev) => {
    if (!start) return;
    const s = start; start = null;
    const dx = ev.clientX - s.clientX, dy = ev.clientY - s.clientY;
    const dur = Math.min(800, Math.max(120, Date.now() - s.t));
    if (Math.hypot(dx, dy) < 8) { tapAt(id, ev); }
    else { swipeAt(id, s, ev, dur); }
  });
  img.addEventListener('pointercancel', () => { start = null; });
  const card = document.getElementById('card-' + id);
  const ob = ensureObserver();
  if (ob && card) ob.observe(card);   // 进入可视区（含 300px 预加载）才开流
  else startStream(id);               // 不支持 IntersectionObserver 时退回立即开流
}

export function pointOnScreen(img, ev) {
  // object-fit: contain 时把点击点映射到设备屏幕归一化坐标
  const r = img.getBoundingClientRect();
  const nw = img.naturalWidth || 402, nh = img.naturalHeight || 874;
  const scale = Math.min(r.width / nw, r.height / nh);
  const dw = nw * scale, dh = nh * scale;
  const ox = r.left + (r.width - dw) / 2, oy = r.top + (r.height - dh) / 2;
  const x = (ev.clientX - ox) / dw, y = (ev.clientY - oy) / dh;
  return { x: Math.max(0, Math.min(1, x)), y: Math.max(0, Math.min(1, y)) };
}

function syncEnabled() {
  const cb = $('syncMode');
  return !!(cb && cb.checked && store.selected.size > 0);
}

export async function tapAt(id, ev) {
  ev.stopPropagation();
  const img = document.getElementById('img-' + id);
  if (!img) return;
  const p = pointOnScreen(img, ev);
  try {
    if (syncEnabled()) {
      const ids = Array.from(store.selected);
      const r = await api('/groups/adhoc/actions', {
        method: 'POST',
        body: JSON.stringify({ device_ids: ids, action: 'tap', params: { x: p.x, y: p.y, norm: true }, jitter_ms: 300 }),
      });
      say(`同步点按 (${p.x.toFixed(2)},${p.y.toFixed(2)}) → ${r.ok}/${r.total} 成功` + (r.failed ? `，失败 ${r.failed}` : ''));
    } else {
      await api(`/devices/${encodeURIComponent(id)}/tap`, { method: 'POST', body: JSON.stringify({ x: p.x, y: p.y, norm: true }) });
      say(`tap ${id.slice(0, 8)} (${p.x.toFixed(2)},${p.y.toFixed(2)})`);
    }
    if (store.recording) refreshRec();
  } catch (e) { say('点按失败: ' + e.message); }
}

export async function swipeAt(id, fromEv, toEv, duration_ms) {
  const img = document.getElementById('img-' + id);
  if (!img) return;
  const a = pointOnScreen(img, fromEv), b = pointOnScreen(img, toEv);
  try {
    if (syncEnabled()) {
      const r = await api('/groups/adhoc/actions', {
        method: 'POST',
        body: JSON.stringify({
          device_ids: Array.from(store.selected), action: 'swipe',
          params: { x1: a.x, y1: a.y, x2: b.x, y2: b.y, duration_ms, norm: true }, jitter_ms: 300,
        }),
      });
      say(`同步滑动 (${a.x.toFixed(2)},${a.y.toFixed(2)})→(${b.x.toFixed(2)},${b.y.toFixed(2)}) · ${r.ok}/${r.total} 成功` + (r.failed ? `，失败 ${r.failed}` : ''));
    } else {
      await api(`/devices/${encodeURIComponent(id)}/swipe`, {
        method: 'POST',
        body: JSON.stringify({ x1: a.x, y1: a.y, x2: b.x, y2: b.y, duration_ms, norm: true }),
      });
      say(`swipe ${id.slice(0, 8)} (${a.x.toFixed(2)},${a.y.toFixed(2)})→(${b.x.toFixed(2)},${b.y.toFixed(2)}) ${duration_ms}ms`);
    }
    if (store.recording) refreshRec();
  } catch (e) { say('滑动失败: ' + e.message); }
}

export { pressButton, screenshotDevice, retryDevice, editAlias };
