// client-settings.js — 「AI 设置」弹层：写 data_root/llm.json（GET/PUT /client/llm），api_key 不回显。
import { $, api, toast } from './api.js';

function show(dlg, on) {
  if (!dlg) return;
  dlg.classList.toggle('hidden', !on);
  dlg.classList.toggle('open', on);
}

export function closeLlmSettings() {
  show($('llmDlg'), false);
}

async function refresh() {
  try {
    const s = await api('/client/llm', { silent: true });
    const st = $('llmStatus');
    if (st) {
      st.textContent = s.configured
        ? `已配置（来源 ${s.source || 'file'}，尾号 …${s.key_tail || '????'}）`
        : '未配置：填 API Key 后保存即可用 AI 对话';
    }
    const key = $('llmKey');
    if (key) { key.value = ''; key.placeholder = s.configured ? `已保存（…${s.key_tail || '????'}），留空不修改` : 'sk-...'; }
    const base = $('llmBase');
    if (base && document.activeElement !== base) base.value = s.base_url || '';
    const model = $('llmModel');
    if (model && document.activeElement !== model) model.value = s.model || '';
  } catch (e) { /* token 未填时静默 */ }
}

export async function openLlmSettings() {
  show($('llmDlg'), true);
  await refresh();
}

export async function saveLlmSettings() {
  const apiKey = ($('llmKey')?.value || '').trim();
  const baseUrl = ($('llmBase')?.value || '').trim();
  const model = ($('llmModel')?.value || '').trim();
  try {
    const s = await api('/client/llm', {
      method: 'PUT',
      body: JSON.stringify({ api_key: apiKey, base_url: baseUrl, model }),
    });
    toast(`已保存 AI 设置（${s.source || 'file'}，尾号 …${s.key_tail || '????'}）`, 'ok');
    await refresh();
  } catch (e) {
    toast('保存失败: ' + e.message, 'err');
  }
}

export function initClientSettings() {
  $('llmSettingsBtn')?.addEventListener('click', () => {
    $('moreMenu')?.classList.add('hidden');
    openLlmSettings();
  });
  $('llmSaveBtn')?.addEventListener('click', saveLlmSettings);
  $('llmCloseBtn')?.addEventListener('click', closeLlmSettings);
  const dlg = $('llmDlg');
  if (dlg) dlg.addEventListener('click', (ev) => { if (ev.target === dlg) closeLlmSettings(); });
  document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape' && dlg && !dlg.classList.contains('hidden')) closeLlmSettings();
  });
}
