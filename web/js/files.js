// files.js — 设备文件（Agent）：file.list/push/pull/delete + gallery.push。
import { $, api, escHtml, toast } from './api.js';

let fileEntries = [];

function fileLog(line) {
  const el = $('fileLog');
  if (!el) return;
  el.textContent += line + '\n';
  el.scrollTop = el.scrollHeight;
}

async function fileCall(method, params) {
  const el = $('fileAgent');
  const aid = el && el.value;
  if (!aid) throw new Error('没有在线 Agent');
  const r = await api(`/agents/${encodeURIComponent(aid)}/call`, { method: 'POST', body: JSON.stringify({ method, params }) });
  return r.result;
}

function renderFileEntries() {
  const box = $('fileList');
  if (!box) return;
  box.innerHTML = '';
  if (!fileEntries.length) {
    const empty = document.createElement('div');
    empty.className = 'muted';
    empty.textContent = '（空目录或无文件）';
    box.appendChild(empty);
    return;
  }
  for (const e of fileEntries) {
    const row = document.createElement('div');
    row.className = 'list-row';
    const name = document.createElement('span');
    name.className = 'grow';
    name.textContent = (e.is_dir ? '📁 ' : '📄 ') + e.name;
    name.title = e.path + ' · ' + (e.is_dir ? '目录' : e.size + ' 字节');
    if (e.is_dir) name.onclick = () => browseFiles(e.path);
    row.appendChild(name);
    if (!e.is_dir) {
      const dl = document.createElement('button');
      dl.className = 'btn sm ghost';
      dl.textContent = '下载';
      dl.onclick = () => downloadFile(e).catch((err) => fileLog('下载失败: ' + err.message));
      const del = document.createElement('button');
      del.className = 'btn sm ghost';
      del.textContent = '删除';
      del.onclick = () => deleteFile(e).catch((err) => fileLog('删除失败: ' + err.message));
      row.appendChild(dl);
      row.appendChild(del);
    }
    box.appendChild(row);
  }
}

export async function browseFiles(path) {
  const el = $('fileAgent');
  const aid = el && el.value;
  if (!aid) { if ($('fileStatus')) $('fileStatus').textContent = '没有在线 Agent'; return; }
  const clean = String(path || '').trim().replace(/^\/+|\/+$/g, '');
  try {
    const r = await fileCall('file.list', { path: clean });
    fileEntries = r.entries || [];
    $('filePath').value = r.path || '';
    $('fileStatus').textContent = `${aid} · ${r.base}${r.path ? '/' + r.path : ''} · ${fileEntries.length} 项`;
    renderFileEntries();
  } catch (e) { $('fileStatus').textContent = '列目录失败: ' + e.message; }
}

export function fileUp() {
  const parts = ($('filePath').value || '').split('/').filter(Boolean);
  parts.pop();
  browseFiles(parts.join('/'));
}

function readFileB64(file) {
  return new Promise((resolve, reject) => {
    const fr = new FileReader();
    fr.onerror = () => reject(new Error('读取文件失败'));
    fr.onload = () => {
      const s = String(fr.result || '');
      const i = s.indexOf(',');
      resolve(i >= 0 ? s.slice(i + 1) : s);
    };
    fr.readAsDataURL(file);
  });
}

export async function uploadFiles() {
  const aid = $('fileAgent').value;
  if (!aid) { $('fileStatus').textContent = '没有在线 Agent'; return; }
  const files = Array.from($('fileUpload').files || []);
  if (!files.length) { $('fileStatus').textContent = '请先选择文件'; return; }
  const toGallery = $('fileToGallery').checked;
  const cur = ($('filePath').value || '').replace(/^\/+|\/+$/g, '');
  let ok = 0, fail = 0;
  for (const f of files) {
    try {
      const b64 = await readFileB64(f);
      if (toGallery && (f.type || '').startsWith('image/')) {
        const r = await fileCall('gallery.push', { filename: f.name, mime: f.type || 'image/png', data_b64: b64 });
        fileLog(`🖼 相册 ${f.name} → ${r.uri} (${r.size}B)`);
      } else {
        const path = cur ? (cur + '/' + f.name) : f.name;
        const r = await fileCall('file.push', { path, data_b64: b64 });
        fileLog(`⬆ ${r.path} (${r.size}B)`);
      }
      ok++;
    } catch (e) { fileLog(`❌ ${f.name}: ${e.message}`); fail++; }
  }
  $('fileStatus').textContent = `上传完成 ${ok} 成功 / ${fail} 失败` + (toGallery ? '（图片模式=相册）' : '');
  $('fileUpload').value = '';
  await browseFiles(cur);
}

async function downloadFile(e) {
  const r = await fileCall('file.pull', { path: e.path });
  const bin = atob(r.data_b64 || '');
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  const blob = new Blob([bytes], { type: 'application/octet-stream' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = e.name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 3000);
  fileLog(`⬇ ${e.path} (${r.size}B) 已下载`);
}

async function deleteFile(e) {
  if (!window.confirm(`删除 ${e.path}？`)) return;
  const r = await fileCall('file.delete', { path: e.path, recursive: !!e.is_dir });
  fileLog(`🗑 ${e.path} deleted=${r.deleted}`);
  await browseFiles($('filePath').value);
}

export function initFiles() {
  const bind = (id, fn) => { const b = $(id); if (b) b.addEventListener('click', fn); };
  bind('fileBrowseBtn', () => browseFiles($('filePath').value));
  bind('fileUpBtn', fileUp);
  bind('fileUploadBtn', uploadFiles);
  const sel = $('fileAgent');
  if (sel) sel.addEventListener('change', () => browseFiles(''));
  window.addEventListener('phonectl:agents-loaded', () => {
    if ($('fileAgent') && $('fileAgent').value && !$('fileStatus').textContent) browseFiles('');
  });
  // 若 Agent 下拉已有值（agents 先加载），首屏自动浏览根目录
  setTimeout(() => { if ($('fileAgent') && $('fileAgent').value && !$('fileStatus').textContent) browseFiles(''); }, 1200);
}
