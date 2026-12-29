// scripts.js — JS 脚本（单 Agent）与群控脚本（勾选设备）：运行/停止/SSE 日志。
import { $, api, escHtml, getToken, say, toast } from './api.js';
import { store } from './store.js';

let agentsCache = [];
let jsScriptId = null, jsES = null, jsESAgent = null;
const jsSeen = new Set();
let groupScriptId = null;

export async function loadAgents() {
  try {
    const d = await api('/agents', { silent: true });
    agentsCache = d.agents || [];
    store.agents = agentsCache;
    fillAgentSelect($('jsAgent'));
    fillAgentSelect($('fileAgent'));
    if (agentsCache.length) connectJsEvents();
    const fsel = $('fileAgent');
    if (fsel && fsel.value && $('fileStatus') && !$('fileStatus').textContent) {
      window.dispatchEvent(new CustomEvent('phonectl:agents-loaded'));
    }
  } catch (e) { /* ignore */ }
}

function fillAgentSelect(sel) {
  if (!sel) return;
  const cur = sel.value;
  sel.innerHTML = agentsCache.map((a) =>
    `<option value="${escHtml(a.agent_id)}">${escHtml(a.name || a.agent_id)} · ${a.online ? '在线' : '离线'}</option>`).join('')
    || '<option value="">（无 Agent）</option>';
  if (cur && agentsCache.some((a) => a.agent_id === cur)) sel.value = cur;
}

export function connectJsEvents() {
  const sel = $('jsAgent');
  const aid = sel && sel.value;
  if (!aid || jsESAgent === aid) return;
  if (jsES) jsES.close();
  jsESAgent = aid;
  jsSeen.clear();
  jsES = new EventSource(`/agents/${encodeURIComponent(aid)}/events/stream?token=${encodeURIComponent(getToken())}`);
  jsES.onmessage = (ev) => { try { appendJsEvent(JSON.parse(ev.data)); } catch (e) { /* ignore */ } };
  jsES.onopen = () => { if ($('jsStatus') && !$('jsStatus').textContent) $('jsStatus').textContent = '事件流已连接'; };
  jsES.onerror = () => { /* EventSource 自动重连 */ };
}

function appendJsEvent(e) {
  if (!e || e.id === undefined) return;
  if (jsSeen.has(e.id)) return;
  jsSeen.add(e.id);
  const ev = e.event || '', p = e.payload || {};
  let line = '';
  if (ev === 'log') line = `[log] ${p.line}`;
  else if (ev === 'script.started') line = `▶ 开始 ${p.script_id || ''}`;
  else if (ev === 'script.exit') {
    line = `■ 结束 ${p.script_id || ''} · status=${p.status} · ${p.duration_ms ?? '?'}ms` +
      (p.result !== null && p.result !== undefined ? ` · result=${JSON.stringify(p.result)}` : '') +
      (p.error ? ` · error=${p.error}` : '');
  } else if (ev === 'ui.float.click') line = `🖱 悬浮窗按钮 ${p.button_id || ''}（${p.text || ''}）`;
  else if (ev === 'ui.float.event') line = `🖱 悬浮窗事件 ${p.event || ''} ${p.data || ''}`;
  else return;
  const log = $('jsLog');
  if (!log) return;
  log.textContent += line + '\n';
  log.scrollTop = log.scrollHeight;
}

export function clearJsLog() {
  if ($('jsLog')) $('jsLog').textContent = '';
  if ($('jsStatus')) $('jsStatus').textContent = '';
  jsSeen.clear();
}

export async function runJs() {
  const aid = $('jsAgent').value, src = $('jsSource').value;
  if (!aid) { $('jsStatus').textContent = '没有在线 Agent'; return; }
  if (!src.trim()) { $('jsStatus').textContent = '请填写 JS 源码'; return; }
  let params = null;
  const ptxt = $('jsParams').value.trim();
  if (ptxt) {
    try { params = JSON.parse(ptxt); }
    catch (e) { $('jsStatus').textContent = 'params JSON 错误: ' + e.message; return; }
  }
  connectJsEvents();
  $('jsStatus').textContent = '运行中…';
  try {
    const r = await api(`/agents/${encodeURIComponent(aid)}/scripts/run`, {
      method: 'POST',
      body: JSON.stringify({ source: src, params, wait_s: 10, encrypt: !!($('jsEncrypt') && $('jsEncrypt').checked) }),
    });
    jsScriptId = r.script_id;
    $('jsStatus').textContent = `${r.script_id} · state=${r.state}` +
      (r.duration_ms ? ` · ${r.duration_ms}ms` : '') +
      (r.result !== null && r.result !== undefined ? ` · result=${JSON.stringify(r.result).slice(0, 300)}` : '') +
      (r.error ? ` · ${r.error}` : '');
    try {
      const evs = await api(`/agents/${encodeURIComponent(aid)}/events?limit=100`, { silent: true });
      for (const e of (evs.events || [])) {
        if ((e.payload || {}).script_id === r.script_id) appendJsEvent(e);
      }
    } catch (_) { /* ignore */ }
  } catch (e) { $('jsStatus').textContent = '错误: ' + e.message; }
}

export async function stopJs() {
  const aid = $('jsAgent').value;
  if (!aid || !jsScriptId) { $('jsStatus').textContent = '没有正在运行的脚本'; return; }
  try {
    const r = await api(`/agents/${encodeURIComponent(aid)}/scripts/${encodeURIComponent(jsScriptId)}/stop`, { method: 'POST', body: '{}' });
    $('jsStatus').textContent = `已发送停止 ${jsScriptId} · was_running=${r.was_running}`;
  } catch (e) { $('jsStatus').textContent = '停止失败: ' + e.message; }
}

export async function runGroupJs() {
  const ids = Array.from(store.selected);
  if (!ids.length) { $('grpStatus').textContent = '请先勾选设备（仅 Agent 设备支持脚本）'; return; }
  const src = $('grpSource').value;
  if (!src.trim()) { $('grpStatus').textContent = '请填写群控 JS 源码'; return; }
  let params = null;
  const ptxt = $('grpParams').value.trim();
  if (ptxt) {
    try { params = JSON.parse(ptxt); }
    catch (e) { $('grpStatus').textContent = 'params JSON 错误: ' + e.message; return; }
  }
  $('grpStatus').textContent = `向 ${ids.length} 台设备下发中…`;
  $('grpLog').textContent = '';
  try {
    const r = await api('/groups/adhoc/scripts/run', {
      method: 'POST',
      body: JSON.stringify({ device_ids: ids, source: src, params, wait_s: 10, encrypt: !!$('grpEncrypt').checked }),
    });
    groupScriptId = r.script_id;
    $('grpStatus').textContent = `${r.script_id} · ok=${r.ok}/${r.total} failed=${r.failed}`;
    for (const it of (r.results || [])) {
      const line = `• ${it.agent_id || it.device_id || '?'} · ${it.ok ? (it.state || 'ok') : 'ERROR'}` +
        (it.duration_ms ? ` · ${it.duration_ms}ms` : '') +
        (it.result !== null && it.result !== undefined ? ` · result=${JSON.stringify(it.result).slice(0, 120)}` : '') +
        (it.error ? ` · ${typeof it.error === 'string' ? it.error : JSON.stringify(it.error)}` : '') +
        ((it.logs && it.logs.length) ? `\n  log: ${it.logs.join(' | ')}` : '');
      $('grpLog').textContent += line + '\n';
    }
  } catch (e) { $('grpStatus').textContent = '错误: ' + e.message; }
}

export async function stopGroupJs() {
  const ids = Array.from(store.selected);
  if (!ids.length || !groupScriptId) { $('grpStatus').textContent = '没有可停止的群控脚本'; return; }
  try {
    const r = await api('/groups/adhoc/scripts/stop', { method: 'POST', body: JSON.stringify({ device_ids: ids, script_id: groupScriptId }) });
    $('grpStatus').textContent = `已发送停止 ${groupScriptId} · ok=${r.ok}/${r.ok + r.failed}`;
  } catch (e) { $('grpStatus').textContent = '停止失败: ' + e.message; }
}

export function initScripts() {
  const bind = (id, fn) => { const b = $(id); if (b) b.addEventListener('click', fn); };
  bind('jsRunBtn', runJs);
  bind('jsStopBtn', stopJs);
  bind('jsClearBtn', clearJsLog);
  bind('grpRunBtn', runGroupJs);
  bind('grpStopBtn', stopGroupJs);
  const sel = $('jsAgent');
  if (sel) sel.addEventListener('change', connectJsEvents);
}
