// client-about.js — 「关于」弹层：版本信息、更新（检查/下载/安装）。
// 接口：GET /client/status、GET /client/update、POST /client/update/download|apply
import { $, api, toast } from './api.js';

let cached = { status: null, update: null, downloaded: null };

function show(dlg, on) {
  if (!dlg) return;
  dlg.classList.toggle('hidden', !on);
  dlg.classList.toggle('open', on);
}

export function closeAbout() {
  show($('aboutDlg'), false);
}

function kv(k, v) {
  return `<span class="k">${k}</span><span>${v}</span>`;
}

function renderInfo() {
  const st = cached.status;
  const el = $('aboutInfo');
  if (!el) return;
  if (!st) { el.textContent = '—'; return; }
  el.innerHTML =
    kv('版本', `${st.version}`) +
    kv('运行方式', st.frozen ? '打包运行时' : '源码 / 仓库模式') +
    kv('数据目录', `<code>${st.data_root}</code>`) +
    kv('环境自检', st.ok ? '通过' : `有缺项（${(st.summary && st.summary.missing || []).join(', ') || '见横幅'}）`);
}

function renderUpdate() {
  const u = cached.update;
  const text = $('aboutUpdate');
  const msg = $('aboutUpdateMsg');
  const btnDl = $('aboutDownloadBtn');
  const btnApply = $('aboutApplyBtn');
  if (!text) return;
  if (!u) { text.textContent = '—'; return; }
  if (!u.manifest_configured) {
    text.textContent = '未配置更新源：设置环境变量 PHONECTL_UPDATE_MANIFEST 指向 release-manifest.json 后可检查更新';
  } else if (u.ok === false) {
    text.textContent = `检查失败：${u.error}${u.message ? '（' + u.message + '）' : ''}`;
  } else if (u.update_available) {
    text.textContent = `有更新：${u.current} → ${u.latest}${u.notes ? '（' + u.notes + '）' : ''}`;
  } else {
    text.textContent = `已是最新（${u.current}），更新源最新 ${u.latest}`;
  }
  const canDl = !!(u.ok && u.update_available && u.artifact && u.artifact.url);
  if (btnDl) {
    btnDl.disabled = !canDl;
    btnDl.title = canDl ? '下载并校验 sha256' : (u.ok && !u.artifact ? 'manifest 里没有当前平台的产物' : '先检查到有可用更新');
  }
  const dl = cached.downloaded || (u && u.downloaded);
  const canApply = !!(dl && dl.path && u.frozen);
  if (btnApply) {
    btnApply.disabled = !canApply;
    btnApply.title = canApply ? '替换应用并重启（会自动关闭当前页面）' : (!u.frozen ? '仅打包运行时可用' : '先下载更新包');
  }
  if (msg && dl && dl.path && !msg.textContent) {
    msg.textContent = `已下载：${dl.name || dl.path}（${dl.size || '?'} 字节）`;
  }
}

function updateFromStatus(st) {
  // /client/status 里的 update 已经是「比对过 manifest」的结果，直接映射成面板口径，省一次请求
  const u = st && st.update;
  if (!u) return null;
  return {
    ok: !u.error,
    error: u.error || '',
    manifest_configured: !!u.manifest_configured,
    update_available: !!u.available,
    current: u.current || st.version,
    latest: u.latest || '',
    notes: u.notes || '',
    artifact: u.artifact || null,
    checked_at: '',
    downloaded: null,
    frozen: !!st.frozen,
  };
}

async function refreshAll() {
  try { cached.status = await api('/client/status', { silent: true }); } catch (e) { /* ignore */ }
  if (!cached.update) cached.update = updateFromStatus(cached.status);
  renderInfo();
  renderUpdate();
}

async function checkUpdate() {
  const msg = $('aboutUpdateMsg');
  if (msg) msg.textContent = '正在检查更新…';
  try {
    cached.update = await api('/client/update', { silent: true });
    if (msg) msg.textContent = cached.update.ok === false ? '' : `已检查（${cached.update.checked_at || ''}）`;
  } catch (e) {
    cached.update = { ok: false, manifest_configured: true, error: e.detail || e.message };
  }
  renderUpdate();
}

async function downloadUpdate() {
  const msg = $('aboutUpdateMsg');
  const btn = $('aboutDownloadBtn');
  if (btn) btn.disabled = true;
  if (msg) msg.textContent = '正在下载并校验 sha256…';
  try {
    const r = await api('/client/update/download', { method: 'POST', body: '{}' });
    cached.downloaded = r;
    toast(`已下载更新包（${r.size} 字节，sha256 校验通过）`, 'ok');
    if (msg) msg.textContent = `已下载并校验：${r.path}`;
  } catch (e) {
    cached.downloaded = null;
    if (msg) msg.textContent = '下载失败：' + (e.detail || e.message);
    toast('下载失败: ' + (e.detail || e.message), 'err');
  }
  renderUpdate();
}

async function applyUpdate() {
  const msg = $('aboutUpdateMsg');
  if (!window.confirm('安装更新会替换当前应用并重启，确认继续？')) return;
  if (msg) msg.textContent = '正在准备替换应用…';
  try {
    const r = await api('/client/update/apply', { method: 'POST', body: JSON.stringify({}) });
    if (msg) msg.textContent = `已开始替换：${r.target || ''}（应用随后自动重启）`;
    toast('更新已就绪，应用即将重启', 'ok');
  } catch (e) {
    if (msg) msg.textContent = '安装失败：' + (e.detail || e.message);
    toast('安装失败: ' + (e.detail || e.message), 'err');
  }
}

export async function openAbout() {
  show($('aboutDlg'), true);
  const msg = $('aboutUpdateMsg');
  if (msg) msg.textContent = '';
  await refreshAll();
}

export function initClientAbout() {
  $('aboutBtn')?.addEventListener('click', () => {
    $('moreMenu')?.classList.add('hidden');
    openAbout();
  });
  $('aboutCheckBtn')?.addEventListener('click', checkUpdate);
  $('aboutDownloadBtn')?.addEventListener('click', downloadUpdate);
  $('aboutApplyBtn')?.addEventListener('click', applyUpdate);
  $('aboutCloseBtn')?.addEventListener('click', closeAbout);
  const dlg = $('aboutDlg');
  if (dlg) dlg.addEventListener('click', (ev) => { if (ev.target === dlg) closeAbout(); });
  document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape' && dlg && !dlg.classList.contains('hidden')) closeAbout();
  });
}
