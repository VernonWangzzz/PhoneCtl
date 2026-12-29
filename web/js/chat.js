// chat.js — AI 对话（POST /api/chat SSE）：goal / 模板 / 范围 / dry-run / token 预算。
import { $, getToken, escHtml, toast } from './api.js';
import { store } from './store.js';

function logLine(text, kind) {
  const box = $('chatLog');
  if (!box) return;
  const d = document.createElement('div');
  d.className = 'chat-line' + (kind ? ' ' + kind : '');
  d.textContent = text;
  box.appendChild(d);
  box.scrollTop = box.scrollHeight;
}

export async function sendChat() {
  const goal = $('goal').value.trim();
  const tpl = $('chatTemplate').value;
  if (!goal && !tpl) return;
  const target = store.selected.size ? Array.from(store.selected)[0] : store.current;
  const scope = $('chatScope').value;
  let devices = { mode: 'single', device_id: target };
  if (scope === 'all') devices = 'all';
  else if (scope === 'selected') {
    const ids = Array.from(store.selected);
    if (!ids.length) { logLine('勾选设备为空，请先在设备卡勾选'); return; }
    devices = { mode: 'ids', device_ids: ids };
  }
  const box = $('chatLog');
  box.textContent = '';
  try {
    const body = {
      goal, device_id: target, devices, dry_run: $('chatDryRun').checked,
      max_tokens: +($('chatMaxTokens').value || 0),
    };
    if (tpl) body.template = tpl;
    const r = await fetch('/api/chat', {
      method: 'POST',
      headers: { 'X-PhoneCtl-Token': getToken(), 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    if (!r.ok) { logLine('错误: ' + r.status + ' ' + (await r.text()).slice(0, 200)); return; }
    const reader = r.body.getReader(), dec = new TextDecoder();
    let buf = '';
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let idx;
      while ((idx = buf.indexOf('\n')) >= 0) {
        const line = buf.slice(0, idx).trim();
        buf = buf.slice(idx + 1);
        if (!line.startsWith('data:')) continue;
        let ev;
        try { ev = JSON.parse(line.slice(5).trim()); } catch (e) { continue; }
        if (ev.type === 'tool') logLine((ev.ok ? '✔ ' : '✘ ') + ev.name + ' ' + JSON.stringify(ev.args).slice(0, 100) + ' → ' + JSON.stringify(ev.result).slice(0, 140));
        else if (ev.type === 'assistant' && ev.content) logLine('🤖 ' + ev.content);
        else if (ev.type === 'answer') logLine('✅ ' + ev.content);
        else if (ev.type === 'ask_human') logLine('🙋 ' + ev.reason);
        else if (ev.type === 'error') logLine('✘ ' + ev.reason);
        else if (ev.type === 'done') {
          logLine((ev.ok ? '完成' : '未完成') + ' · ' + (ev.ok ? (ev.report || '') : (ev.reason || '')) +
            (ev.devices ? ' · 设备=' + ev.devices.join(',') : '') + (ev.dry_run ? ' · dry-run' : '') +
            (ev.tokens_used ? ' · tokens=' + ev.tokens_used : ''));
        }
      }
    }
  } catch (e) { logLine('请求失败: ' + e.message); }
}

export function initChat() {
  const b = $('chatSendBtn');
  if (b) b.addEventListener('click', sendChat);
  const goal = $('goal');
  if (goal) goal.addEventListener('keydown', (ev) => { if ((ev.metaKey || ev.ctrlKey) && ev.key === 'Enter') sendChat(); });
}
