// runs.js — 运行时间线：POST /flows/{name}/run + SSE /runs/{id}/events（失败回退轮询）。
import { $, api, escHtml, getToken, toast } from './api.js';
import { store } from './store.js';
import { icon } from './icons.js';

const pollTimers = new Map();

function runCardHtml(name, runId) {
  return `
    <div class="run-card" id="run-${escHtml(runId)}">
      <div class="run-head">
        <b>${escHtml(name)}</b>
        <span class="muted mono">${escHtml(runId)}</span>
        <span class="pill" data-role="state"><i class="dot"></i><span>运行中…</span></span>
      </div>
      <div class="run-steps" data-role="steps"></div>
      <div class="run-foot muted small" data-role="foot"></div>
    </div>`;
}

function stepLine(ev) {
  const ok = String(ev.verdict || '').toLowerCase() === 'ok' || ev.verdict === true;
  const mark = ok ? '✔' : '✘';
  const cls = ok ? 'st-ok' : 'st-fail';
  return `<div class="run-step">
      <span class="st-idx">${escHtml(ev.index ?? '')}</span>
      <span class="${cls}">${mark}</span>
      <span class="st-op">${escHtml(ev.op || '')}</span>
      <span class="st-time">${escHtml(ev.verdict ?? '')}</span>
      <span class="muted small" title="${escHtml(ev.detail || '')}">${escHtml(String(ev.detail || '').slice(0, 40))}</span>
    </div>`;
}

function finishRun(runId, ok, error) {
  const card = document.getElementById('run-' + runId);
  if (!card) return;
  const pill = card.querySelector('[data-role="state"]');
  pill.className = 'pill ' + (ok ? 'ok' : 'err');
  pill.querySelector('span').textContent = ok ? '完成' : ('失败' + (error ? ': ' + String(error).slice(0, 60) : ''));
  const foot = card.querySelector('[data-role="foot"]');
  foot.innerHTML = `<a href="/runs/${encodeURIComponent(runId)}/report.md?token=${encodeURIComponent(getToken())}" target="_blank" rel="noopener">report.md</a>` +
    ` · run ${escHtml(runId)}`;
}

/** 起一个 run 并在「运行」面板渲染时间线。返回 run_id。 */
export async function startRun(name, deviceId) {
  const box = $('runs');
  let h;
  try {
    h = await api(`/flows/${encodeURIComponent(name)}/run`, { method: 'POST', body: JSON.stringify({ device_id: deviceId, vars: {} }) });
  } catch (e) {
    if (box) box.innerHTML = '<div class="muted">' + escHtml(e.message) + '</div>';
    throw e;
  }
  if (box) {
    const wrap = document.createElement('div');
    wrap.innerHTML = runCardHtml(name, h.run_id);
    box.prepend(wrap.firstElementChild);
    while (box.querySelectorAll('.run-card').length > 20) box.querySelectorAll('.run-card')[box.querySelectorAll('.run-card').length - 1].remove();
  }
  window.dispatchEvent(new CustomEvent('phonectl:show-tab', { detail: { tab: 'runs' } }));
  subscribeRun(h.run_id);
  return h.run_id;
}

function subscribeRun(runId) {
  const card = () => document.getElementById('run-' + runId);
  const append = (ev) => {
    const c = card();
    if (!c) return;
    if (ev.type === 'step') {
      c.querySelector('[data-role="steps"]').insertAdjacentHTML('beforeend', stepLine(ev));
    } else if (ev.type === 'done') {
      finishRun(runId, !!ev.ok, ev.error);
      cleanup();
    } else if (ev.type === 'error') {
      finishRun(runId, false, ev.error);
      cleanup();
    }
  };
  let es = null;
  let poll = null;
  let done = false;
  const cleanup = () => {
    done = true;
    if (es) { try { es.close(); } catch (e) { /* ignore */ } es = null; }
    if (poll) { clearInterval(poll); poll = null; }
    pollTimers.delete(runId);
  };
  const resync = () => {
    if (done) return;
    cleanup();
    poll = setInterval(async () => {
      try {
        const s = await api(`/runs/${encodeURIComponent(runId)}`, { silent: true });
        if (s.state !== 'running') {
          const c = card();
          if (c) {
            c.querySelector('[data-role="steps"]').innerHTML = (s.result?.steps || []).map(stepLine).join('');
            finishRun(runId, s.state === 'done' && !!s.result?.ok, s.error || s.result?.error);
          }
          cleanup();
        }
      } catch (e) { cleanup(); }
    }, 700);
    pollTimers.set(runId, poll);
  };
  try {
    es = new EventSource(`/runs/${encodeURIComponent(runId)}/events?token=${encodeURIComponent(getToken())}`);
    const onAny = (m) => { try { append(JSON.parse(m.data)); } catch (e) { /* ignore */ } };
    es.onmessage = onAny;
    // 后端 SSE 的 event 名就是事件类型（start/step/done/error），必须逐个监听
    for (const t of ['start', 'step', 'done', 'error']) es.addEventListener(t, onAny);
    es.onerror = () => resync();
  } catch (e) { resync(); }
}

export function stopAllRunTimers() {
  for (const [id, t] of pollTimers) { clearInterval(t); pollTimers.delete(id); }
  toast('已停止运行轮询', 'info');
}
