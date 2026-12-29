// shortcuts.js — 键盘快捷键与帮助弹层（输入框聚焦时不触发）。
import { $ } from './api.js';
import { store, visibleDevices } from './store.js';
import { loadDevices, renderDevices } from './devices.js';
import { openDevice, closeDrawer, drawerOpen } from './device-panel.js';

function isTyping(target) {
  if (!target) return false;
  const tag = (target.tagName || '').toLowerCase();
  return tag === 'input' || tag === 'textarea' || tag === 'select' || target.isContentEditable;
}

export function toggleHelp(force) {
  const el = $('kbdHelp');
  const cb = $('helpToggle');
  if (!el) return;
  const cur = cb ? cb.checked : el.classList.contains('open');
  const open = typeof force === 'boolean' ? force : !cur;
  if (cb) cb.checked = open;
  el.classList.toggle('open', open);
}

function focusStep(dir) {
  const cards = Array.from(document.querySelectorAll('#devices .card'));
  if (!cards.length) return;
  const ids = cards.map((c) => c.id.slice(5));
  let i = store.current ? ids.indexOf(store.current) : -1;
  i = i < 0 ? 0 : (i + dir + ids.length) % ids.length;
  store.current = ids[i];
  cards.forEach((c) => c.classList.toggle('focused', c.id.slice(5) === store.current));
  const card = document.getElementById('card-' + store.current);
  if (card) card.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
}

export function initShortcuts() {
  // 按钮/「知道了」是 label(for=helpToggle)，原生切复选框；这里把状态同步到 .open（Esc 判断用）
  const cb = $('helpToggle');
  const dlg = $('kbdHelp');
  if (cb && dlg) {
    cb.addEventListener('change', () => dlg.classList.toggle('open', cb.checked));
    dlg.addEventListener('click', (ev) => { if (ev.target === dlg) toggleHelp(false); }); // 点遮罩关闭
  }
  document.addEventListener('keydown', (ev) => {
    if (ev.metaKey || ev.ctrlKey || ev.altKey) return;
    if (ev.key === 'Escape') {
      if ($('kbdHelp') && $('kbdHelp').classList.contains('open')) { toggleHelp(false); return; }
      if (drawerOpen()) { closeDrawer(); return; }
      const menu = $('moreMenu');
      if (menu && !menu.classList.contains('hidden')) { menu.classList.add('hidden'); return; }
      document.querySelectorAll('.card-menu').forEach((m) => m.classList.add('hidden'));
      return;
    }
    if (isTyping(ev.target)) return;
    if (ev.key === '?') { ev.preventDefault(); toggleHelp(); return; }
    if (ev.key === '/') { ev.preventDefault(); const s = $('devSearch'); if (s) s.focus(); return; }
    if (ev.key === 'r') { ev.preventDefault(); loadDevices(); return; }
    if (ev.key === 's') {
      const cb = $('syncMode');
      if (cb) { cb.checked = !cb.checked; renderDevices(); }
      return;
    }
    if (ev.key === 'j') { ev.preventDefault(); focusStep(1); return; }
    if (ev.key === 'k') { ev.preventDefault(); focusStep(-1); return; }
    if (ev.key === 'Enter' && store.current && visibleDevices().some((d) => d.id === store.current)) {
      ev.preventDefault();
      openDevice(store.current);
      return;
    }
  });
}
