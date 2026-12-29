// wda-guide.js — iPhone WDA 修复引导弹层：诊断（GET /devices/{id}/guide）+ 步骤 + 重试/重建按钮。
import { $, api, toast } from './api.js';

let currentId = '';

function el(id) { return document.getElementById(id); }

export function closeWdaGuide() {
  const d = el('wdaGuideDlg');
  if (!d) return;
  d.classList.add('hidden');
  d.classList.remove('open');
}

function setBusy(btn, busy, text) {
  if (!btn) return;
  btn.disabled = !!busy;
  if (busy) { btn.dataset.old = btn.textContent; btn.textContent = text || '处理中…'; }
  else if (btn.dataset.old) { btn.textContent = btn.dataset.old; delete btn.dataset.old; }
}

function jobText(g) {
  const lines = [];
  lines.push(`诊断码: ${g.code || '-'}    时间: ${g.checked_at || '-'}`);
  lines.push(`WDA 地址: ${g.wda_url || '-'}    可达: ${g.wda_reachable ? '是' : '否'}    ${g.probe_detail || ''}`);
  lines.push(`已配置: ${g.configured ? '是' : '否'}    xcodebuild: ${g.env && g.env.xcodebuild ? '有' : '无'}` +
    `    node: ${g.env && g.env.node ? '有' : '无'}    npm: ${g.env && g.env.npm ? '有' : '无'}`);
  if (g.state_dir) lines.push(`状态目录: ${g.state_dir}`);
  const j = g.last_job;
  if (j) {
    lines.push('');
    lines.push(`最近一次 WDA 任务: ${j.action || '-'}  ${j.state || '-'}  (${j.created_at || '-'})`);
    if (j.error) lines.push(`错误: ${j.error}`);
    if (j.log_path) lines.push(`日志: ${j.log_path}`);
    if (j.log_tail) lines.push('--- 日志尾部 ---\n' + String(j.log_tail).slice(-900));
  } else {
    lines.push('');
    lines.push('还没有 WDA 任务记录（点「重试连接」会自动启动一次）。');
  }
  return lines.join('\n');
}

function render(g) {
  const title = el('wgTitle');
  const detail = el('wgDetail');
  const steps = el('wgSteps');
  const actions = el('wgActions');
  const job = el('wgJob');
  const meta = el('wgMeta');
  if (!title || !detail || !steps || !actions || !job) return;
  title.textContent = g.title || 'WDA 修复引导';
  detail.textContent = g.detail || '';
  steps.innerHTML = '';
  for (const s of (g.steps || [])) {
    const li = document.createElement('li');
    li.textContent = s;
    steps.appendChild(li);
  }
  actions.innerHTML = '';
  for (const a of (g.actions || [])) {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'btn sm' + (a.id === 'retry' || a.id === 'rebuild' ? '' : ' ghost');
    b.textContent = a.label || a.id;
    b.dataset.wgAction = a.id;
    b.addEventListener('click', () => onAction(a.id, b, g));
    actions.appendChild(b);
  }
  job.textContent = jobText(g);
  const box = el('wgJobBox');
  if (box) box.open = !!(g.last_job && (g.last_job.error || g.last_job.state === 'failed'));
  if (meta) meta.textContent = `设备 ${g.device_id || currentId} · 检查于 ${g.checked_at || ''}`;
}

async function refreshStreams() {
  try {
    const m = await import('./devices.js');
    if (currentId && m.startStream) m.startStream(currentId);
    if (m.loadDevices) await m.loadDevices();
  } catch (e) { /* ignore */ }
}

async function onAction(id, btn, g) {
  if (id === 'refresh') { await loadAndShow(currentId); return; }
  if (id === 'copy_cmd') {
    const text = g.command || 'phonectl repair --rebuild';
    try { await navigator.clipboard.writeText(text); toast('已复制：' + text, 'ok'); }
    catch (e) { toast('复制失败：' + text, 'warn'); }
    return;
  }
  if (id === 'copy_udid') {
    const text = g.device_id || currentId;
    try { await navigator.clipboard.writeText(text); toast('已复制设备 UDID：' + text, 'ok'); }
    catch (e) { toast('复制失败：' + text, 'warn'); }
    return;
  }
  if (id === 'retry' || id === 'rebuild') {
    const rebuild = id === 'rebuild';
    setBusy(btn, true, rebuild ? '正在重新构建 WDA（约 1–3 分钟）…' : '重试中…');
    try {
      const r = await api(`/devices/${encodeURIComponent(currentId)}/repair${rebuild ? '?rebuild=true' : ''}`,
        { method: 'POST', silent: true });
      if (r && r.ok) {
        toast(rebuild ? 'WDA 已重建并启动' : '已恢复', 'ok');
        await refreshStreams();
        await loadAndShow(currentId);
      } else {
        toast(rebuild ? '重建后仍未恢复，按引导步骤检查' : '仍未恢复，按引导步骤检查', 'warn');
        if (r && r.guide) render(r.guide);
        else await loadAndShow(currentId);
      }
    } catch (e) {
      toast('修复失败：' + (e && e.message ? e.message : e), 'warn');
      await loadAndShow(currentId);
    } finally {
      setBusy(btn, false);
    }
  }
}

export async function openWdaGuide(id, guide) {
  currentId = id || '';
  const dlg = el('wdaGuideDlg');
  if (!dlg) return;
  dlg.classList.remove('hidden');
  dlg.classList.add('open');
  if (guide) { render(guide); return; }
  const detail = el('wgDetail');
  if (detail) detail.textContent = '正在诊断…';
  try {
    const g = await api(`/devices/${encodeURIComponent(currentId)}/guide`, { silent: true });
    render(g);
  } catch (e) {
    if (detail) detail.textContent = '诊断失败：' + (e && e.message ? e.message : e);
  }
}

async function loadAndShow(id) { return openWdaGuide(id, null); }

export function initWdaGuide() {
  const dlg = el('wdaGuideDlg');
  if (!dlg) return;
  el('wgCloseBtn')?.addEventListener('click', closeWdaGuide);
  dlg.addEventListener('click', (ev) => { if (ev.target === dlg) closeWdaGuide(); });
  document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape' && !dlg.classList.contains('hidden')) closeWdaGuide();
  });
}
