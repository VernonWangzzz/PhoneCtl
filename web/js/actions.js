// actions.js — 单台设备操作：按键 / 输入 / 截图 / 别名 / 修复（devices.js 与 device-panel.js 共用，避免循环依赖）。
import { api, getToken, say, toast, downloadBlob } from './api.js';
import { store } from './store.js';
import { refreshRec } from './flows.js';

export async function pressButton(id, key) {
  try {
    await api(`/devices/${encodeURIComponent(id)}/press`, { method: 'POST', body: JSON.stringify({ button: key }) });
    say(`${key} → ${id.slice(0, 8)}`);
    if (store.recording) refreshRec();
    return true;
  } catch (e) { toast(`${key} 失败: ${e.message}`, 'err'); return false; }
}

export async function typeText(id, text, submit = false) {
  await api(`/devices/${encodeURIComponent(id)}/type`, { method: 'POST', body: JSON.stringify({ text, submit }) });
  say(`已向 ${id.slice(0, 8)} 输入 ${text.length} 字` + (submit ? '（submit）' : ''));
  if (store.recording) refreshRec();
}

export async function screenshotDevice(id) {
  try {
    const r = await api(`/devices/${encodeURIComponent(id)}/screenshot?token=${encodeURIComponent(getToken())}`, { silent: true });
    const blob = await r.blob();
    const jpg = blob.type.includes('jpeg');
    downloadBlob(blob, `shot-${id.slice(0, 8)}-${Date.now()}.${jpg ? 'jpg' : 'png'}`);
    toast('截图已保存', 'ok');
  } catch (e) {
    toast('截图失败: ' + e.message, 'err');
  }
}

export async function editAlias(id) {
  const d = store.devices.find((x) => x.id === id) || {};
  const name = window.prompt('设备别名（留空清除）', d.alias || '');
  if (name === null) return;
  try {
    await api('/devices/' + encodeURIComponent(id) + '/alias', { method: 'PUT', body: JSON.stringify({ alias: name.trim() }) });
    const { loadDevices } = await import('./devices.js');
    await loadDevices();
    say(name.trim() ? `别名已设为「${name.trim()}」` : '别名已清除');
  } catch (e) { say('设置别名失败: ' + e.message); }
}

export async function retryDevice(id) {
  say('重试 ' + id.slice(0, 8) + '…');
  try {
    const r = await api(`/devices/${encodeURIComponent(id)}/repair`, { method: 'POST', silent: true });
    if (r && r.ok) {
      say('已恢复，刷新中');
    } else if (r && r.guide) {
      say('仍未恢复，已打开 WDA 修复引导');
      const g = await import('./wda-guide.js');
      g.openWdaGuide(id, r.guide);
    } else {
      say('仍不可用（点设备卡「WDA 修复引导」看诊断）');
    }
    const { startStream, loadDevices } = await import('./devices.js');
    startStream(id);
    await loadDevices();
  } catch (e) { say('重试失败: ' + e.message); }
}
