// api.js — token 管理、统一 fetch 封装、toast、DOM 小工具。
export const $ = (id) => document.getElementById(id);

export function escHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

// token 可来自 ?token= 或 localStorage（URL query 会写入 localStorage，之后刷新不必再带）
let token = new URLSearchParams(location.search).get('token') || localStorage.getItem('phonectl_token') || '';
if (token) localStorage.setItem('phonectl_token', token);

export function getToken() { return token; }
export function hasToken() { return !!token; }
export function setToken(t) {
  token = String(t || '').trim();
  localStorage.setItem('phonectl_token', token);
}

/** 顶层状态提示（顶栏 hint），轻量；重要反馈走 toast。 */
export function say(msg) {
  const el = $('hint');
  if (el) el.textContent = msg;
}

export function toast(msg, kind = 'info', ms = 3200) {
  const box = $('toasts');
  const text = String(msg == null ? '' : msg);
  if (!box) { console.log('[toast]', kind, text); return; }
  const el = document.createElement('div');
  el.className = 'toast ' + kind;
  el.textContent = text;
  box.appendChild(el);
  setTimeout(() => { el.classList.add('out'); setTimeout(() => el.remove(), 250); }, ms);
  while (box.children.length > 4) box.firstElementChild.remove();
}

/**
 * 带 token 的 fetch。返回 JSON 或原始 Response（图片/文本）。
 * opt.silent = true 时不弹错误 toast（后台轮询用）。
 */
export async function api(path, opt = {}) {
  const o = { ...opt };
  const silent = !!o.silent;
  delete o.silent;
  o.headers = Object.assign({ 'X-PhoneCtl-Token': token, 'Content-Type': 'application/json' }, o.headers || {});
  const r = await fetch(path, o);
  if (!r.ok) {
    let detail = '';
    try { detail = (await r.json()).detail || ''; } catch (e) { detail = (await r.text().catch(() => '')) || ''; }
    const err = new Error(r.status + ' ' + String(detail).slice(0, 200));
    err.status = r.status;
    err.detail = String(detail);
    if (!silent) {
      if (r.status === 401) toast('token 无效或未填写：点右上「⋯」粘贴 token 后连接', 'err');
      else if (String(detail).includes('device_busy')) toast('iPhone Use 会话被另一个会话占用（serve 正持有），稍后重试', 'warn');
      else toast('请求失败: ' + err.message, 'err');
    }
    throw err;
  }
  const ct = r.headers.get('content-type') || '';
  return ct.includes('json') ? r.json() : r;
}

/** 触发浏览器下载（截图/文件用）。 */
export function downloadBlob(blob, filename) {
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 3000);
}
