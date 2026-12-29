// flows.js — 流程列表、流程编辑/校验/保存、录制开关；运行交给 runs.js。
import { $, api, escHtml, say, toast } from './api.js';
import { store, deviceName } from './store.js';
import { icon } from './icons.js';
import { startRun } from './runs.js';

export async function loadFlows() {
  try {
    const d = await api('/flows', { silent: true });
    store.flows = d.flows || [];
    renderFlows();
  } catch (e) {
    const box = $('flows');
    if (box) box.innerHTML = '<div class="muted">' + escHtml(e.message) + '</div>';
  }
}

function renderFlows() {
  const box = $('flows');
  if (!box) return;
  if (!store.flows.length) {
    box.innerHTML = '<div class="muted small">还没有流程；可以「● 录制」后手动操作生成，或点上方「新建流程」。</div>';
    return;
  }
  box.innerHTML = store.flows.map((f) => `
    <div class="flow-card" data-flow="${escHtml(f.name)}">
      <div class="fc-head">
        <span class="fc-name">${escHtml(f.name)}</span>
        <span class="muted small">${Number(f.steps) || 0} 步</span>
      </div>
      ${f.description ? `<div class="fc-desc" title="${escHtml(f.description)}">${escHtml(f.description)}</div>` : '<div class="fc-desc"></div>'}
      <div class="fc-actions">
        <button class="btn sm" data-act="run">${icon('play', 13)} 运行</button>
        <button class="btn sm ghost" data-act="edit">${icon('edit', 13)} 编辑</button>
      </div>
    </div>`).join('');
  box.querySelectorAll('.flow-card').forEach((card) => {
    const name = card.dataset.flow;
    card.querySelector('[data-act="run"]').addEventListener('click', () => runFlow(name));
    card.querySelector('[data-act="edit"]').addEventListener('click', () => editFlow(name));
    const desc = card.querySelector('.fc-desc');
    desc.addEventListener('click', () => desc.classList.toggle('open'));
  });
}

export async function editFlow(name) {
  try {
    if (name) {
      const d = await api('/flows/' + encodeURIComponent(name));
      $('flowName').value = name;
      $('flowJson').value = JSON.stringify(d.flow, null, 2);
      $('editMsg').textContent = d.path || '';
    } else {
      $('flowName').value = 'my-flow';
      $('flowJson').value = JSON.stringify({ description: '', steps: [{ op: 'observe' }] }, null, 2);
      $('editMsg').textContent = '新流程（保存前会走 parse_flow 校验）';
    }
  } catch (e) {
    $('editMsg').textContent = e.message;
  }
  $('editor').classList.remove('hidden');
  window.dispatchEvent(new CustomEvent('phonectl:show-tab', { detail: { tab: 'flows' } }));
}

export function closeEditor() { $('editor').classList.add('hidden'); }

function parsedFlow() {
  try { return JSON.parse($('flowJson').value); }
  catch (e) { $('editMsg').textContent = 'JSON 解析失败: ' + e.message; return null; }
}

export async function validateFlow() {
  const flow = parsedFlow();
  if (!flow) return;
  try {
    const r = await api('/flows/validate', { method: 'POST', body: JSON.stringify({ flow }) });
    $('editMsg').textContent = `✔ 校验通过：${r.steps} 步`;
  } catch (e) { $('editMsg').textContent = '✘ ' + e.message; }
}

export async function saveFlow() {
  const flow = parsedFlow();
  if (!flow) return;
  try {
    const name = $('flowName').value.trim();
    const r = await api('/flows/save', { method: 'POST', body: JSON.stringify({ name, flow }) });
    $('editMsg').textContent = `✔ 已保存 ${r.path}`;
    toast(`流程「${name}」已保存`, 'ok');
    loadFlows();
  } catch (e) { $('editMsg').textContent = '✘ ' + e.message; }
}

export function runFlow(name) {
  const target = store.selected.size ? Array.from(store.selected)[0] : store.current;
  return startRun(name, target);
}

/* ---------------- 录制 ---------------- */
export async function refreshRec() {
  try {
    const s = await api('/record/status', { silent: true });
    if (s.recording) $('recInfo').textContent = '录制中 ' + s.steps.length + ' 步：' + s.steps.slice(-2).map((x) => x.op).join(' ; ');
  } catch (e) { /* ignore */ }
}

export async function toggleRecord() {
  try {
    if (!store.recording) {
      await api('/record/start', { method: 'POST', body: '{}' });
      store.recording = true;
      $('recBtn').textContent = '■ 停止录制';
      $('recBtn').classList.add('recording');
      $('recInfo').textContent = '录制中 0 步';
    } else {
      const name = prompt('流程名', 'recorded-' + new Date().toISOString().slice(0, 10).replace(/-/g, ''));
      if (!name) return;
      const r = await api('/record/stop', { method: 'POST', body: JSON.stringify({ name }) });
      store.recording = false;
      $('recBtn').textContent = '● 录制';
      $('recBtn').classList.remove('recording');
      $('recInfo').textContent = `已保存 ${name}.json（${r.flow.steps.length} 步）`;
      toast(`录制已保存为流程「${name}」`, 'ok');
      loadFlows();
    }
  } catch (e) { $('recInfo').textContent = '录制错误: ' + e.message; }
}

export function initFlows() {
  const bind = (id, fn) => { const b = $(id); if (b) b.addEventListener('click', fn); };
  bind('newFlowBtn', () => editFlow(null));
  bind('validateFlowBtn', validateFlow);
  bind('saveFlowBtn', saveFlow);
  bind('closeEditorBtn', closeEditor);
  // 检查器「加入流程」需要知道编辑器是否打开
  window.phonectlFlowOpen = () => !$('editor').classList.contains('hidden') && !!$('flowJson');
  window.phonectlAppendStep = (step) => {
    try {
      const flow = JSON.parse($('flowJson').value || '{}');
      flow.steps = flow.steps || [];
      flow.steps.push(step);
      $('flowJson').value = JSON.stringify(flow, null, 2);
      $('editMsg').textContent = `已加入步骤（共 ${flow.steps.length} 步）：` + JSON.stringify(step);
      return true;
    } catch (e) { return false; }
  };
}
