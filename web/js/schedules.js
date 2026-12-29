// schedules.js — 定时任务面板（/schedules CRUD + 立即执行）。
import { $, api, escHtml, say, toast } from './api.js';
import { store } from './store.js';

function schedTrigger(r) {
  return r.cron ? ('cron ' + r.cron) : (r.interval ? ('每 ' + r.interval + 's') : '—');
}

function renderSchedules() {
  const box = $('schedList');
  if (!box) return;
  if (!store.schedules.length) { box.innerHTML = '<span class="muted">暂无定时任务</span>'; return; }
  box.innerHTML = '';
  for (const r of store.schedules) {
    const row = document.createElement('div');
    row.className = 'sched-row';
    const last = r.last_run_at ? (' · 上次 ' + (r.last_ok ? '✔' : '✘') + ' ' + String(r.last_run_at).slice(5, 16)) : '';
    const title = document.createElement('div');
    title.textContent = `${r.name} · ${r.kind || 'flow'} · ${schedTrigger(r)}${last}`;
    title.style.cssText = 'word-break:break-all';
    row.appendChild(title);
    if (r.last_error) {
      const err = document.createElement('div');
      err.className = 'muted';
      err.textContent = String(r.last_error).slice(0, 120);
      row.appendChild(err);
    }
    const btns = document.createElement('div');
    btns.className = 'chips';
    const bRun = document.createElement('button');
    bRun.textContent = '立即执行';
    bRun.className = 'btn sm ghost';
    bRun.onclick = () => runScheduleNow(r.name);
    const bDel = document.createElement('button');
    bDel.textContent = '删除';
    bDel.className = 'btn sm ghost';
    bDel.onclick = () => deleteSchedule(r.name);
    btns.appendChild(bRun);
    btns.appendChild(bDel);
    row.appendChild(btns);
    box.appendChild(row);
  }
}

export async function loadSchedules() {
  try {
    const r = await api('/schedules', { silent: true });
    store.schedules = r.schedules || [];
    renderSchedules();
  } catch (_) { /* ignore */ }
}

export async function saveSchedule() {
  const name = ($('schedName').value || '').trim();
  if (!name) { say('先填定时任务名'); return; }
  const kind = $('schedKind').value;
  const body = { name, kind };
  const cron = ($('schedCron').value || '').trim();
  const iv = $('schedInterval').value;
  if (cron) body.cron = cron;
  else if (iv) body.interval = Number(iv);
  else { say('cron 与间隔秒至少填一个'); return; }
  if (kind === 'ai') {
    body.goal = ($('schedGoal').value || '').trim();
    body.template = ($('schedTemplate').value || '').trim() || null;
    body.dry_run = $('schedDryRun').checked;
  } else {
    body.flow = ($('schedFlow').value || '').trim();
  }
  try {
    await api('/schedules', { method: 'POST', body: JSON.stringify(body) });
    await loadSchedules();
    say(`定时任务「${name}」已保存`);
    toast(`定时任务「${name}」已保存`, 'ok');
  } catch (e) { say('保存定时任务失败: ' + e.message); }
}

export async function runScheduleNow(name) {
  say(`立即执行「${name}」…`);
  try {
    const r = await api('/schedules/' + encodeURIComponent(name) + '/run', { method: 'POST' });
    await loadSchedules();
    say(`定时任务「${name}」` + (r.ok ? ('完成 · ' + (r.run_id || '')) : ('失败: ' + (r.error || ''))));
  } catch (e) { await loadSchedules(); say('执行失败: ' + e.message); }
}

export async function deleteSchedule(name) {
  if (!window.confirm('删除定时任务「' + name + '」？')) return;
  try {
    await api('/schedules/' + encodeURIComponent(name), { method: 'DELETE' });
    await loadSchedules();
    say(`定时任务「${name}」已删除`);
  } catch (e) { say('删除失败: ' + e.message); }
}

export function initSchedules() {
  const bind = (id, fn) => { const b = $(id); if (b) b.addEventListener('click', fn); };
  bind('schedSaveBtn', saveSchedule);
  bind('schedRefreshBtn', loadSchedules);
}
