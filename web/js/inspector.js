// inspector.js — 元素检查器：observe 节点树 + 截图 bbox 高亮 + 生成 flow 步骤（草稿或直接写进打开的流程编辑器）。
import { $, api, escHtml, getToken, toast, say } from './api.js';
import { store, saveDraftSteps, deviceName } from './store.js';
import { icon } from './icons.js';

let obs = null;        // 最近一次 /observe 结果
let selIdx = null;     // 当前选中节点下标
let obsDevice = null;  // 当前 observe 的设备 id

export function initInspector() {
  const bind = (id, fn) => { const b = $(id); if (b) b.addEventListener('click', fn); };
  bind('inspLoadBtn', () => loadInspector($('inspDevice').value));
  bind('inspAddTap', () => addSelected('tap'));
  bind('inspAddXY', () => addSelected('xy'));
  bind('inspCopy', copySelector);
  bind('inspClearDraft', () => { store.draftSteps = []; saveDraftSteps(); renderDraft(); toast('草稿已清空', 'info'); });
  const sel = $('inspDevice');
  if (sel) sel.addEventListener('change', () => { if (sel.value) loadInspector(sel.value); });
  window.addEventListener('phonectl:show-tab', (ev) => {
    const d = ev.detail || {};
    if (d.tab !== 'inspector') return;
    syncInspectorDevices(d.device || store.current);
    if (d.device) loadInspector(d.device);
    else if (!obs) loadInspector($('inspDevice').value);
  });
  renderDraft();
}

export function syncInspectorDevices(preferId) {
  const sel = $('inspDevice');
  if (!sel) return;
  const cur = preferId || sel.value || store.current;
  const opts = store.devices.map((d) =>
    `<option value="${escHtml(d.id)}">${escHtml(deviceName(d))} · ${escHtml(d.platform || '')} · ${escHtml(d.state || '')}</option>`).join('');
  sel.innerHTML = opts || '<option value="">（无设备）</option>';
  if (cur && store.devices.some((d) => d.id === cur)) sel.value = cur;
}

export async function loadInspector(deviceId) {
  const id = deviceId || store.current;
  const status = $('inspStatus');
  if (!id) { if (status) status.textContent = '没有可用设备'; return; }
  obsDevice = id;
  if (status) status.textContent = '读取页面（observe）中…';
  try {
    obs = await api(`/devices/${encodeURIComponent(id)}/observe`, { silent: true });
    selIdx = null;
    renderTree();
    renderShot();
    renderProps();
    if (status) {
      status.textContent = `已读取 ${id.slice(0, 12)} · ${(obs.nodes || []).length} 个节点` +
        ` · ${obs.width || '?'}×${obs.height || '?'}` + (obs.shot_path ? '' : ' · 无截图路径');
    }
  } catch (e) {
    obs = null;
    if (status) status.textContent = '读取失败: ' + e.message;
    toast('observe 失败: ' + e.message, 'err');
  }
}

function rectOf(n) {
  const r = n && n.rect;
  if (!Array.isArray(r) || r.length < 4) return null;
  const [x, y, w, h] = r.map(Number);
  if (![x, y, w, h].every((v) => Number.isFinite(v))) return null;
  return { x, y, w, h };
}

function nodeText(n) {
  return String(n.label || n.value || n.name || n.content_desc || '').trim();
}

function renderTree() {
  const box = $('inspTree');
  if (!box) return;
  const nodes = (obs && obs.nodes) || [];
  if (!nodes.length) { box.innerHTML = '<div class="muted small" style="padding:8px">没有节点（该驱动可能无节点树，如 HID/CoreDevice/Web，用 OCR 文本）</div>'; return; }
  box.innerHTML = nodes.map((n, i) => {
    const t = String(n.type || '');
    const txt = nodeText(n);
    return `<div class="insp-node" data-idx="${i}">
        <span class="ntype">${escHtml(t)}</span>
        <span class="nlabel" title="${escHtml(txt)}">${escHtml(txt || '—')}</span>
        ${n.value && n.value !== txt ? `<span class="muted small" title="value">[${escHtml(String(n.value).slice(0, 16))}]</span>` : ''}
      </div>`;
  }).join('');
  box.querySelectorAll('.insp-node').forEach((row) => {
    row.addEventListener('click', () => selectNode(Number(row.dataset.idx)));
  });
}

function renderShot() {
  const img = $('inspImg');
  const boxes = $('inspBoxes');
  if (!img || !obsDevice) return;
  img.src = `/devices/${encodeURIComponent(obsDevice)}/screenshot?token=${encodeURIComponent(getToken())}&t=${Date.now()}`;
  img.onload = () => drawBoxes();
  img.onerror = () => { if (boxes) boxes.innerHTML = ''; };
  drawBoxes();
}

function drawBoxes() {
  const boxes = $('inspBoxes');
  const nodes = (obs && obs.nodes) || [];
  const W = Number(obs && obs.width) || 0, H = Number(obs && obs.height) || 0;
  if (!boxes) return;
  boxes.innerHTML = '';
  if (!W || !H) return;
  nodes.forEach((n, i) => {
    const r = rectOf(n);
    if (!r) return;
    const div = document.createElement('div');
    div.className = 'insp-box' + (i === selIdx ? ' sel' : '');
    div.dataset.idx = String(i);
    div.style.left = (100 * r.x / W) + '%';
    div.style.top = (100 * r.y / H) + '%';
    div.style.width = (100 * r.w / W) + '%';
    div.style.height = (100 * r.h / H) + '%';
    boxes.appendChild(div);
  });
  // 在图上点击 → 命中面积最小的节点
  const shot = $('inspShot');
  if (shot && !shot.dataset.bound) {
    shot.dataset.bound = '1';
    shot.addEventListener('click', (ev) => {
      if (!obs) return;
      const img = $('inspImg');
      const W2 = Number(obs.width) || img.naturalWidth || 1, H2 = Number(obs.height) || img.naturalHeight || 1;
      const rc = img.getBoundingClientRect();
      const x = (ev.clientX - rc.left) / rc.width * W2, y = (ev.clientY - rc.top) / rc.height * H2;
      let best = -1, bestArea = Infinity;
      (obs.nodes || []).forEach((n, i) => {
        const r = rectOf(n);
        if (!r) return;
        if (x < r.x || y < r.y || x > r.x + r.w || y > r.y + r.h) return;
        const area = r.w * r.h;
        if (area < bestArea) { bestArea = area; best = i; }
      });
      if (best >= 0) selectNode(best);
    });
  }
}

function selectNode(i) {
  selIdx = i;
  document.querySelectorAll('#inspTree .insp-node').forEach((row) => row.classList.toggle('sel', Number(row.dataset.idx) === i));
  document.querySelectorAll('#inspBoxes .insp-box').forEach((b) => b.classList.toggle('sel', Number(b.dataset.idx) === i));
  renderProps();
}

function selectors(n) {
  const r = rectOf(n);
  const txt = nodeText(n);
  const tap = txt ? `tap ${txt}` : '';
  const xy = r ? `tapxy ${Math.round(r.x + r.w / 2)} ${Math.round(r.y + r.h / 2)}` : '';
  return { tap, xy, txt, rect: r };
}

function renderProps() {
  const box = $('inspProps');
  const ocr = $('inspOcr');
  if (ocr) ocr.textContent = obs ? ('OCR/文本: ' + String(obs.screen_text || '').slice(0, 400)) : '';
  if (!box) return;
  const n = obs && obs.nodes && obs.nodes[selIdx];
  if (!n) { box.textContent = '选一个节点看属性和选择器（点左侧树或右侧截图上的边框）'; return; }
  const s = selectors(n);
  box.textContent = JSON.stringify({ index: selIdx, node: n, selector: { tap: s.tap, xy: s.xy } }, null, 2);
}

function currentSelector() {
  const n = obs && obs.nodes && obs.nodes[selIdx];
  return n ? selectors(n) : null;
}

function addSelected(kind) {
  const s = currentSelector();
  if (!s) { toast('先选一个节点', 'warn'); return; }
  const op = kind === 'tap' ? s.tap : s.xy;
  if (!op) { toast('该节点没有可用的文字或矩形', 'warn'); return; }
  const step = { op };
  if (window.phonectlFlowOpen && window.phonectlFlowOpen() && window.phonectlAppendStep && window.phonectlAppendStep(step)) {
    toast('已加入打开中的流程编辑器', 'ok');
    return;
  }
  store.draftSteps.push(step);
  saveDraftSteps();
  renderDraft();
  toast(`已加入草稿（${store.draftSteps.length} 步）`, 'ok');
}

function copySelector() {
  const s = currentSelector();
  if (!s) { toast('先选一个节点', 'warn'); return; }
  const text = [s.tap, s.xy].filter(Boolean).join(' | ');
  navigator.clipboard?.writeText(text).then(() => toast('已复制: ' + text, 'ok'), () => toast('复制失败', 'warn'));
}

function renderDraft() {
  const box = $('inspDraft');
  if (!box) return;
  const n = store.draftSteps.length;
  box.innerHTML = '';
  const span = document.createElement('span');
  span.textContent = n ? `草稿步骤 ${n} 条：${JSON.stringify(store.draftSteps.slice(-3))}` : '草稿：点「加入流程」把节点写成步骤（或打开流程编辑器直接追加）';
  box.appendChild(span);
  if (n) {
    const fill = document.createElement('button');
    fill.className = 'btn sm ghost';
    fill.textContent = '填入流程编辑器';
    fill.onclick = () => {
      const steps = store.draftSteps.slice();
      if (window.phonectlAppendStep) {
        let ok = 0;
        for (const st of steps) { if (window.phonectlAppendStep(st)) ok++; }
        if (ok) { toast(`已填入 ${ok} 步到流程编辑器`, 'ok'); }
        else toast('先打开「流程」里的编辑器', 'warn');
      } else toast('流程模块未初始化', 'warn');
    };
    const clear = document.createElement('button');
    clear.id = 'inspClearDraft';
    clear.className = 'btn sm ghost';
    clear.textContent = '清空';
    clear.onclick = () => { store.draftSteps = []; saveDraftSteps(); renderDraft(); };
    box.appendChild(fill);
    box.appendChild(clear);
  }
}
