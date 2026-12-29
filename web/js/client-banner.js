// client-banner.js — 环境自检卡片（GET /client/status）：缺依赖/缺资源时在设备区顶部提示可复制的修复命令。
import { $, api, escHtml, hasToken } from './api.js';
import { store } from './store.js';

const HIDE_KEY = 'phonectl_hide_env_banner';
let lastStatus = null;

function row(c) {
  const mark = c.ok ? '✅' : (c.required ? '❌' : '⚠️');
  const hint = (c.hint && !c.ok)
    ? ` <code class="cb-hint">${escHtml(c.hint)}</code> <button class="btn sm ghost cb-copy" type="button" data-hint="${escHtml(c.hint)}">复制</button>`
    : '';
  return `<div class="cb-row"><span class="cb-mark">${mark}</span>`
    + `<span class="cb-name">${escHtml(c.label || c.name)}</span>`
    + `<span class="cb-detail">${escHtml(c.detail || '')}</span>${hint}</div>`;
}

export function renderClientBanner(st) {
  const box = $('clientBanner');
  if (!box) return;
  lastStatus = st || null;
  if (!st) { box.classList.add('hidden'); return; }
  const checks = Array.isArray(st.checks) ? st.checks : [];
  const visible = checks.filter((c) => c.supported !== false);
  const bad = visible.filter((c) => !c.ok);
  const online = (store.devices || []).filter((d) => d.state !== 'offline').length;
  if (!bad.length) {
    if (store.devicesLoaded && !online) {
      box.innerHTML = '<div class="cb-line">未检测到设备：Android 请插 USB 并在手机上开「USB 调试」；iPhone 需先装 Xcode 与 iPhone-use</div>';
      box.classList.remove('hidden');
    } else {
      box.classList.add('hidden');
    }
    return;
  }
  if (localStorage.getItem(HIDE_KEY) === '1') { box.classList.add('hidden'); return; }
  const required = bad.filter((c) => c.required);
  const optional = bad.filter((c) => !c.required);
  box.innerHTML = `<div class="cb-card">`
    + `<div class="cb-head"><strong>环境自检</strong>`
    + `<span class="muted small">${escHtml(st.version || '')} · ${st.frozen ? '客户端' : '仓库模式'}</span>`
    + `<span class="spacer"></span>`
    + `<button id="cbRefreshBtn" class="btn sm ghost" type="button">重新检测</button>`
    + `<button id="cbHideBtn" class="btn sm ghost" type="button">不再提示</button>`
    + `</div>`
    + [...required, ...optional].map(row).join('')
    + `</div>`;
  box.classList.remove('hidden');
  $('cbRefreshBtn')?.addEventListener('click', () => { loadClientStatus(); });
  $('cbHideBtn')?.addEventListener('click', () => {
    localStorage.setItem(HIDE_KEY, '1');
    box.classList.add('hidden');
  });
  box.querySelectorAll('.cb-copy').forEach((b) => b.addEventListener('click', () => {
    const text = b.dataset.hint || '';
    if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(text).catch(() => {});
  }));
}

export async function loadClientStatus() {
  try {
    const st = await api('/client/status', { silent: true });
    renderClientBanner(st);
    return st;
  } catch (e) {
    return null;
  }
}

export function initClientBanner() {
  window.addEventListener('phonectl:devices-loaded', () => {
    if (lastStatus) renderClientBanner(lastStatus);
    else if (hasToken()) loadClientStatus();
  });
  if (hasToken()) loadClientStatus();
}
