// device-panel.js — 设备详情抽屉：全屏镜像 + 虚拟按键 + 键盘输入 + 截图 + 跳检查器。
import { $, api, escHtml, getToken, toast } from './api.js';
import { store, deviceName } from './store.js';
import { icon } from './icons.js';
import { pressButton, typeText, screenshotDevice } from './actions.js';

let currentId = null;

export function openDevice(id, opts = {}) {
  currentId = id;
  const d = store.devices.find((x) => x.id === id) || { id, name: id };
  const box = $('drawer');
  box.innerHTML = `
    <div class="drawer-head">
      <b>${escHtml(deviceName(d))}</b>
      <span class="muted mono">${escHtml(String(id).slice(0, 20))}</span>
      <button class="btn icon ghost" data-act="full" title="全屏 / 退出全屏" aria-label="全屏或退出全屏" aria-pressed="false">${icon('expand', 16)}</button>
      <button class="btn icon ghost" data-act="close" title="关闭 (Esc)">${icon('x', 16)}</button>
    </div>
    <div class="mirror">
      <img id="drawerImg" alt="${escHtml(deviceName(d))}">
      <div class="loading" id="drawerLoad">正在连流…</div>
    </div>
    <div class="keybar">
      <button class="btn ghost sm" data-act="home">${icon('home', 15)} Home</button>
      <button class="btn ghost sm" data-act="back">${icon('back', 15)} Back</button>
      <button class="btn ghost sm" data-act="shot">${icon('camera', 15)} 截图</button>
      <button class="btn ghost sm" data-act="inspect">${icon('inspect', 15)} 检查器</button>
      <span class="keybar-sep" aria-hidden="true"></span>
      <button class="btn ghost sm" disabled title="驱动暂不支持「切应用」（press 白名单仅 home/back）">切应用</button>
      <button class="btn ghost sm" disabled title="驱动暂不支持旋转">旋转</button>
      <button class="btn ghost sm" disabled title="驱动暂不支持音量键">音量−</button>
      <button class="btn ghost sm" disabled title="驱动暂不支持音量键">音量+</button>
    </div>
    <div class="typebar">
      <input id="drawerType" class="input" placeholder="输入文字，回车发送">
      <label class="sync" title="iOS 输入完成后按回车确认"><input type="checkbox" id="drawerSubmit"> submit</label>
      <button class="btn sm" data-act="send">发送</button>
    </div>
    <div class="muted small">画面来自 /devices/{id}/stream；按键走 /press；输入走 /type。</div>`;
  box.classList.add('open');
  box.classList.toggle('full', !!opts.full);
  const fullBtn = box.querySelector('[data-act="full"]');
  if (fullBtn) fullBtn.setAttribute('aria-pressed', opts.full ? 'true' : 'false');
  const overlay = $('overlay');
  if (overlay) overlay.classList.add('open');

  const img = $('drawerImg');
  const load = $('drawerLoad');
  img.onload = () => { if (load) load.classList.add('hidden'); };
  img.onerror = () => {
    if (load) load.classList.remove('hidden');
    if (load) load.textContent = '暂无画面（锁屏或断流）';
    setTimeout(() => { if (currentId === id) img.src = `/devices/${encodeURIComponent(id)}/stream?token=${encodeURIComponent(getToken())}&t=${Date.now()}`; }, 2500);
  };
  img.src = `/devices/${encodeURIComponent(id)}/stream?token=${encodeURIComponent(getToken())}&t=${Date.now()}`;

  box.querySelectorAll('[data-act]').forEach((btn) => {
    btn.addEventListener('click', () => onAct(btn.dataset.act, id, img));
  });
  const inp = $('drawerType');
  inp.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter') { ev.preventDefault(); send(); }
  });
  if (opts.focusType) inp.focus();
}

async function send() {
  const inp = $('drawerType');
  if (!inp || !currentId) return;
  const text = inp.value;
  if (!text) { toast('请输入文字', 'warn'); return; }
  const submit = !!($('drawerSubmit') && $('drawerSubmit').checked);
  try {
    await typeText(currentId, text, submit);
    inp.value = '';
    toast('已发送输入', 'ok');
  } catch (e) { toast('输入失败: ' + e.message, 'err'); }
}

async function onAct(act, id, img) {
  if (act === 'close') return closeDrawer();
  if (act === 'full') {
    const box = $('drawer');
    const on = !box.classList.contains('full');
    box.classList.toggle('full', on);
    const b = box.querySelector('[data-act="full"]');
    if (b) { b.setAttribute('aria-pressed', on ? 'true' : 'false'); b.title = on ? '退出全屏' : '全屏'; }
    return;
  }
  if (act === 'home' || act === 'back') return void pressButton(id, act);
  if (act === 'shot') return void screenshotDevice(id);
  if (act === 'send') return void send();
  if (act === 'inspect') {
    closeDrawer();
    window.dispatchEvent(new CustomEvent('phonectl:show-tab', { detail: { tab: 'inspector', device: id } }));
  }
}

export function closeDrawer() {
  const box = $('drawer');
  const img = $('drawerImg');
  if (img) img.src = ''; // 断开 MJPEG 订阅
  currentId = null;
  if (box) box.classList.remove('open', 'full');
  const overlay = $('overlay');
  if (overlay) overlay.classList.remove('open');
}

export function drawerOpen() { return !!currentId; }
