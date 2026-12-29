#!/usr/bin/env node
// phone-ctl 主机侧 JS 桥（Node）：同步 JSON-line RPC 到 Python 宿主（phonectl/js_host.py）
// 协议：
//   Python -> Node: {"type":"rpc_result","id":N,"ok":true,"result":...}
//   Node -> Python: {"type":"log","line":"..."} / {"type":"rpc","id":N,"method":"...","params":{...}} / {"type":"done","ok":true,"result":...}
// 用法：node host_bridge.js <script.js> [--params '<json>']
'use strict';

const fs = require('fs');
const vm = require('vm');

let inBuf = '';
function readLineSync() {
  while (true) {
    const idx = inBuf.indexOf('\n');
    if (idx >= 0) {
      const line = inBuf.slice(0, idx);
      inBuf = inBuf.slice(idx + 1);
      return line;
    }
    const chunk = Buffer.alloc(4096);
    let n;
    try {
      n = fs.readSync(0, chunk, 0, chunk.length, null);
    } catch (e) {
      if (e && (e.code === 'EAGAIN' || e.code === 'EINTR')) continue;
      throw e;
    }
    if (n === 0) return null;
    inBuf += chunk.toString('utf8', 0, n);
  }
}

function send(obj) {
  fs.writeSync(1, JSON.stringify(obj) + '\n');
}

let rpcSeq = 0;
function rpc(method, params) {
  const id = ++rpcSeq;
  send({ type: 'rpc', id, method, params: params === undefined ? null : params });
  while (true) {
    const line = readLineSync();
    if (line === null) throw new Error('与宿主连接已断开');
    if (!line.trim()) continue;
    let msg;
    try { msg = JSON.parse(line); } catch (e) { continue; }
    if (msg.type === 'rpc_result' && msg.id === id) {
      if (!msg.ok) throw new Error(String(msg.error || 'rpc failed'));
      return msg.result;
    }
  }
}

function safeJson(v) {
  if (v === undefined) return null;
  try { return JSON.parse(JSON.stringify(v)); } catch (e) { return String(v); }
}

const api = {
  console: { log: function (m) { send({ type: 'log', line: String(m) }); } },
  sleep: function (ms) { rpc('sleep', { ms: Number(ms) || 0 }); return true; },
  tap: function (x, y) { return rpc('tap', { x: Number(x), y: Number(y) }); },
  swipe: function (x1, y1, x2, y2, ms) {
    return rpc('swipe', { x1: Number(x1), y1: Number(y1), x2: Number(x2), y2: Number(y2),
                          duration_ms: ms === undefined ? 300 : Number(ms) });
  },
  longTap: function (x, y, ms) {
    return rpc('swipe', { x1: Number(x), y1: Number(y), x2: Number(x), y2: Number(y),
                          duration_ms: ms === undefined ? 600 : Number(ms) });
  },
  text: function (s) { return rpc('type_text', { text: String(s) }); },
  press: function (k) { return rpc('press', { key: String(k) }); },
  launch: function (bundle) { return rpc('launch', { bundle: String(bundle) }); },
  screenshot: function () { return rpc('screenshot', {}); },
  screenText: function () { return rpc('screen_text', {}); },
  screenSize: function () { return rpc('screen_size', {}); },
  find: function (sel, timeoutMs) {
    return rpc('find', { selector: sel, timeoutMs: timeoutMs === undefined ? 0 : Number(timeoutMs) });
  },
  waitFor: function (sel, timeoutMs) {
    return rpc('find', { selector: sel, timeoutMs: timeoutMs === undefined ? 6000 : Number(timeoutMs) });
  },
  click: function (sel, timeoutMs) {
    return rpc('click', { selector: sel, timeoutMs: timeoutMs === undefined ? 3000 : Number(timeoutMs) });
  },
  clickText: function (t, timeoutMs) {
    return rpc('click_text', { text: String(t), timeoutMs: timeoutMs === undefined ? 6000 : Number(timeoutMs) });
  },
  waitText: function (t, timeoutMs) {
    return rpc('wait_text', { text: String(t), timeoutMs: timeoutMs === undefined ? 6000 : Number(timeoutMs) });
  },
  ocr: function (lang) { return rpc('ocr', { lang: lang ? String(lang) : '' }); },
  ocrText: function (lang) {
    const blocks = api.ocr(lang) || [];
    const out = [];
    for (let i = 0; i < blocks.length; i++) out.push(blocks[i].text);
    return out.join(' ');
  },
  currentPackage: function () { return rpc('current_package', {}); },
  findColor: function (color, tolerance, roi) {
    var r = rpc('find_color', { color: String(color),
      tolerance: tolerance === undefined ? 12 : Number(tolerance), roi: roi === undefined ? null : roi });
    return r && r.found ? r : null;
  },
  findMultiColor: function (colors, tolerance, roi) {
    var r = rpc('find_multi_color', { colors: colors,
      tolerance: tolerance === undefined ? 12 : Number(tolerance), roi: roi === undefined ? null : roi });
    return r && r.found ? r : null;
  },
  findImage: function (templateB64, threshold, roi) {
    var r = rpc('find_image', { templateB64: String(templateB64),
      threshold: threshold === undefined ? 0.8 : Number(threshold), roi: roi === undefined ? null : roi });
    return r && r.found ? r : null;
  },
};

const scriptPath = process.argv[2];
if (!scriptPath) {
  send({ type: 'done', ok: false, error: '缺少脚本路径参数' });
  process.exit(0);
}
let params = {};
for (let i = 3; i < process.argv.length; i++) {
  if (process.argv[i] === '--params' && process.argv[i + 1] !== undefined) {
    try { params = JSON.parse(process.argv[i + 1]); } catch (e) { params = {}; }
    i++;
  }
}
const sandbox = {
  params: params,
  console: api.console,
  sleep: api.sleep,
  tap: api.tap,
  swipe: api.swipe,
  longTap: api.longTap,
  text: api.text,
  press: api.press,
  launch: api.launch,
  screenshot: api.screenshot,
  screenText: api.screenText,
  screenSize: api.screenSize,
  find: api.find,
  waitFor: api.waitFor,
  click: api.click,
  clickText: api.clickText,
  waitText: api.waitText,
  ocr: api.ocr,
  ocrText: api.ocrText,
  currentPackage: api.currentPackage,
  findColor: api.findColor,
  findMultiColor: api.findMultiColor,
  findImage: api.findImage,
  JSON: JSON, Math: Math, Date: Date, parseInt: parseInt, parseFloat: parseFloat,
  isNaN: isNaN, String: String, Number: Number, Boolean: Boolean,
  Array: Array, Object: Object, Error: Error, RegExp: RegExp,
};
try {
  const source = fs.readFileSync(scriptPath, 'utf8');
  const ctx = vm.createContext(sandbox);
  const compatPath = require('path').join(__dirname, 'compat_aliases.js');
  if (fs.existsSync(compatPath)) {
    vm.runInContext(fs.readFileSync(compatPath, 'utf8'), ctx, { filename: 'compat_aliases.js' });
  }
  const result = vm.runInContext(source, ctx, { filename: 'main.js' });
  send({ type: 'done', ok: true, result: safeJson(result) });
} catch (err) {
  const msg = err && (err.stack || err.message) ? String(err.stack || err.message) : String(err);
  send({ type: 'done', ok: false, error: msg });
}
