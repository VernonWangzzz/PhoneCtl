// PhoneCtl Electron 主进程：单实例锁 → 起/复用本机控制面（phonectl serve 边车）→ 开窗口载入设备墙。
//
// 设计要点：
// - 边车（sidecar）就是 `phonectl` 可执行文件：打包态在 `resources/bin/phonectl`（PyInstaller onedir + adb/ffmpeg/scrcpy），
//   源码态回退 `仓库/.venv/bin/python -m phonectl`；
// - 数据目录与 CLI 共用（`~/Library/Application Support/phone-ctl`，可用 PHONECTL_DATA 覆盖），token 读 `<data_dir>/token`；
// - 只杀自己起的边车：若控制面已在运行（比如 CLI 起的），退出时不动它；
// - 下载（截图/blob）走 will-download 直接落到「下载」目录；外链走系统浏览器；
// - `PHONECTL_ELECTRON_NO_WINDOW=1` 时窗口隐藏（`tools/electron-smoke.py` 无人值守验收用）。
'use strict';

const { app, BrowserWindow, Menu, dialog, shell, session } = require('electron');
const { spawn, spawnSync } = require('child_process');
const fs = require('fs');
const http = require('http');
const os = require('os');
const path = require('path');

const HOST = '127.0.0.1';
const PORT = Number(process.env.PHONECTL_HTTP_PORT || 8840);
const BASE = `http://${HOST}:${PORT}`;
const NO_WINDOW = process.env.PHONECTL_ELECTRON_NO_WINDOW === '1';
// 「新建 Web 自动化窗口」是给 Web/H5 自动化调试用的，默认不出现在菜单里（防误触空白窗口）；
// 需要时 PHONECTL_ELECTRON_WEB_WINDOW=1 启动。
const SHOW_WEB_WINDOW = process.env.PHONECTL_ELECTRON_WEB_WINDOW === '1';

// Windows：显式 AppUserModelId（任务栏分组/固定图标按 appId，而不是 exe 路径）
if (process.platform === 'win32') app.setAppUserModelId('com.phonectl.desktop');
const RUN_SETUP_TIMEOUT_MS = 30000;
const HEALTH_WAIT_MS = Number(process.env.PHONECTL_ELECTRON_HEALTH_WAIT_MS || 25000);

let sidecar = null;      // 本进程起的子进程（只有它归我们杀）
let sidecarOwned = false;
let mainWindow = null;
let agentWindow = null;  // Agent 会话页（DSH Web）内置窗口：app 内打开，不跳浏览器
let targetUrl = BASE;
let quitting = false;

app.setName('PhoneCtl');

// 内置 Chromium 远程调试端口（CDP）：Web 自动化驱动直接连它，无需另装 Chrome
const CDP_PORT = Number(process.env.PHONECTL_ELECTRON_CDP_PORT || 9333);
app.commandLine.appendSwitch('remote-debugging-port', String(CDP_PORT));

function log(msg) {
  try { console.log(`[phonectl-electron ${new Date().toISOString()}] ${msg}`); } catch (e) { /* ignore */ }
}

function dataRoot() {
  if (process.env.PHONECTL_DATA) return process.env.PHONECTL_DATA;
  if (process.platform === 'darwin') {
    return path.join(os.homedir(), 'Library', 'Application Support', 'phone-ctl');
  }
  if (process.platform === 'win32') {
    return path.join(process.env.LOCALAPPDATA || path.join(os.homedir(), 'AppData', 'Local'), 'phone-ctl');
  }
  return path.join(os.homedir(), '.local', 'share', 'phone-ctl');
}

/** 打包态：resources/bin/phonectl(.exe)；源码态：null（用仓库 venv 的 python -m phonectl）。 */
function bundledSidecar() {
  if (process.env.PHONECTL_SIDECAR) return process.env.PHONECTL_SIDECAR;
  const exe = process.platform === 'win32' ? 'phonectl.exe' : 'phonectl';
  const p = path.join(process.resourcesPath || '', 'bin', exe);
  return fs.existsSync(p) ? p : null;
}

/** 源码模式下仓库根（electron 目录在 packaging/desktop/electron）。 */
function devRepoRoot() {
  const cand = path.resolve(__dirname, '..', '..', '..');
  return fs.existsSync(path.join(cand, 'phonectl', 'cli.py')) ? cand : null;
}

/** Finder 启动的 app 只有 /usr/bin:/bin：把 homebrew 与 nvm 的 node 目录补进 PATH（可选工具能探测到）。 */
function augmentPath(p) {
  const parts = String(p || '').split(path.delimiter).filter(Boolean);
  const extra = ['/opt/homebrew/bin', '/usr/local/bin'];
  try {
    const nvm = path.join(os.homedir(), '.nvm', 'versions', 'node');
    if (fs.existsSync(nvm)) {
      const vers = fs.readdirSync(nvm).sort().reverse();
      if (vers.length) extra.push(path.join(nvm, vers[0], 'bin'));
    }
  } catch (e) { /* ignore */ }
  for (const e of extra) {
    if (!parts.includes(e)) parts.push(e);
  }
  return parts.join(path.delimiter);
}

function childEnv(extra) {
  return Object.assign({}, process.env, {
    PATH: augmentPath(process.env.PATH),
    PHONECTL_HTTP_PORT: String(PORT),
    PHONECTL_WEB_CDP_URL: process.env.PHONECTL_WEB_CDP_URL || `http://127.0.0.1:${CDP_PORT}`,
    // Windows Electron 壳：告诉边车真正的安装根（PhoneCtl.exe 所在目录），自动更新替换该目录
    PHONECTL_INSTALL_DIR: process.env.PHONECTL_INSTALL_DIR
      || (process.platform === 'win32' && app.isPackaged ? path.dirname(app.getPath('exe')) : ''),
    PYTHONUNBUFFERED: '1',
  }, extra || {});
}

function readToken() {
  try {
    return fs.readFileSync(path.join(dataRoot(), 'token'), 'utf8').trim();
  } catch (e) {
    return '';
  }
}

/** Agent 会话页（DSH Web）端口：服务由 `phonectl agent-web` 拉起（打包版随包内置 Node 24 + DSH）。 */
const AGENT_PORT = Number(process.env.PHONECTL_AGENT_PORT || 8830);
const AGENT_START_WAIT_MS = Number(process.env.PHONECTL_AGENT_START_WAIT_MS || 45000);

/** 边车命令（打包态 resources/bin/phonectl；源码态仓库 venv python -m phonectl）。找不到运行时返回 null。 */
function sidecarCommand(subArgs, extraEnv) {
  const bin = bundledSidecar();
  if (bin) {
    return { cmd: bin, args: subArgs, opts: { env: childEnv(extraEnv), windowsHide: true } };
  }
  const repo = devRepoRoot();
  if (!repo) return null;
  const venvPy = process.platform === 'win32'
    ? path.join(repo, '.venv', 'Scripts', 'python.exe')
    : path.join(repo, '.venv', 'bin', 'python');
  const py = fs.existsSync(venvPy) ? venvPy : (process.platform === 'win32' ? 'python' : 'python3');
  return {
    cmd: py,
    args: ['-m', 'phonectl', ...subArgs],
    opts: { cwd: repo, env: childEnv(Object.assign({ PYTHONPATH: repo }, extraEnv || {})), windowsHide: true },
  };
}

let agentService = null;   // 本进程起的 Agent 会话页服务（phonectl agent-web）

function agentServiceLog() {
  return path.join(dataRoot(), 'agent-web-service.log');
}

/** 懒启动 Agent 会话页服务（DSH Web + phone-ctl MCP）：第一次点「Agent 会话」时拉起，退出时收掉。 */
function ensureAgentService() {
  if (agentService && agentService.exitCode === null) return true;
  const inv = sidecarCommand(['agent-web'], {
    PHONECTL_AGENT_PORT: String(AGENT_PORT),
    PHONECTL_DSH_DIR: process.env.PHONECTL_DSH_DIR
      || (app.isPackaged ? path.join(process.resourcesPath, 'agent', 'dsh') : ''),
  });
  if (!inv) {
    log('Agent 会话服务启动失败：找不到边车运行时');
    return false;
  }
  try {
    const out = fs.openSync(agentServiceLog(), 'a');
    log(`启动 Agent 会话服务: ${inv.cmd} ${inv.args.join(' ')}`);
    agentService = spawn(inv.cmd, inv.args, Object.assign({ stdio: ['ignore', out, out] }, inv.opts));
    agentService.on('exit', (code, sig) => {
      log(`Agent 会话服务退出 code=${code} sig=${sig}`);
      agentService = null;
    });
    agentService.on('error', (e) => {
      log('Agent 会话服务启动异常: ' + (e && e.message ? e.message : e));
      agentService = null;
    });
    return true;
  } catch (e) {
    log('Agent 会话服务启动异常: ' + (e && e.message ? e.message : e));
    return false;
  }
}

function stopAgentService() {
  const child = agentService;
  agentService = null;
  if (!child || child.exitCode !== null) return;
  try {
    child.kill('SIGTERM');
  } catch (e) { /* ignore */ }
  const deadline = Date.now() + 3500;
  const timer = setInterval(() => {
    let alive = false;
    try {
      process.kill(child.pid, 0);
      alive = true;
    } catch (e) {
      alive = false;
    }
    if (!alive || Date.now() > deadline) {
      clearInterval(timer);
      if (alive) {
        try { child.kill('SIGKILL'); } catch (e2) { /* ignore */ }
      }
    }
  }, 150);
}

function httpGet(pathname, timeoutMs) {
  return new Promise((resolve) => {
    const req = http.get({ host: HOST, port: PORT, path: pathname, timeout: timeoutMs || 1000 }, (res) => {
      let body = '';
      res.setEncoding('utf8');
      res.on('data', (c) => {
        if (body.length < 65536) body += c;
      });
      res.on('end', () => resolve({ status: res.statusCode, body }));
    });
    req.on('timeout', () => {
      req.destroy();
      resolve({ status: 0, body: '' });
    });
    req.on('error', () => resolve({ status: 0, body: '' }));
  });
}

async function healthy() {
  const r = await httpGet('/health', 1200);
  return r.status === 200;
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function waitHealthy(timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (await healthy()) return true;
    await sleep(250);
  }
  return false;
}

function logTail() {
  const p = path.join(dataRoot(), 'desktop-serve.log');
  try {
    const t = fs.readFileSync(p, 'utf8');
    return { path: p, tail: t.slice(-600) };
  } catch (e) {
    return { path: p, tail: '' };
  }
}

/** 起边车（或复用已有健康控制面）。返回 {ok, owned, error}。 */
async function startSidecar() {
  if (await healthy()) {
    log(`控制面已在运行，复用 ${BASE}`);
    return { ok: true, owned: false, error: '' };
  }
  fs.mkdirSync(dataRoot(), { recursive: true });
  const logPath = path.join(dataRoot(), 'desktop-serve.log');
  const out = fs.openSync(logPath, 'a');
  const bin = bundledSidecar();
  let cmd;
  let args;
  let opts;
  if (bin) {
    cmd = bin;
    args = ['serve'];
    opts = { env: childEnv(), stdio: ['ignore', out, out], windowsHide: true };
  } else {
    const repo = devRepoRoot();
    if (!repo) {
      fs.closeSync(out);
      return { ok: false, owned: false, error: `找不到内置运行时（resources/bin/phonectl）或源码仓库` };
    }
    const venvPy = process.platform === 'win32'
      ? path.join(repo, '.venv', 'Scripts', 'python.exe')
      : path.join(repo, '.venv', 'bin', 'python');
    const py = fs.existsSync(venvPy) ? venvPy : (process.platform === 'win32' ? 'python' : 'python3');
    // 幂等初始化（token/目录），失败不致命
    spawnSync(py, ['-m', 'phonectl', 'setup', '--non-interactive'], {
      cwd: repo,
      env: childEnv({ PYTHONPATH: repo }),
      stdio: 'ignore',
      timeout: RUN_SETUP_TIMEOUT_MS,
    });
    cmd = py;
    args = ['-m', 'phonectl', 'serve'];
    opts = {
      cwd: repo,
      env: childEnv({ PYTHONPATH: repo }),
      stdio: ['ignore', out, out],
      windowsHide: true,
    };
  }
  log(`启动边车: ${cmd} ${args.join(' ')}`);
  try {
    sidecar = spawn(cmd, args, opts);
  } catch (e) {
    return { ok: false, owned: false, error: `无法启动控制面: ${e && e.message ? e.message : e}` };
  }
  sidecarOwned = true;
  sidecar.on('exit', (code, sig) => {
    log(`边车退出 code=${code} sig=${sig}`);
    sidecar = null;
    if (quitting || NO_WINDOW) return;
    if (code === 0 || sig === 'SIGTERM') {
      // 正常停止（例如「安装并重启」更新流程让 serve 自己退出）：跟着退出，让交接脚本替换并重开新版本
      log('边车正常退出 → 退出 app');
      app.quit();
      return;
    }
    const t = logTail();
    dialog.showErrorBox('PhoneCtl 控制面已退出', `控制面进程退出（code=${code}）。\n日志：${t.path}`);
    app.quit();
  });
  const ok = await waitHealthy(HEALTH_WAIT_MS);
  if (!ok) {
    const t = logTail();
    return { ok: false, owned: true, error: `控制面启动超时（${BASE}/health 未就绪）。\n日志：${t.path}\n${t.tail}` };
  }
  return { ok: true, owned: true, error: '' };
}

function stopSidecar() {
  if (!sidecar || !sidecarOwned) return;
  const child = sidecar;
  sidecarOwned = false;
  try {
    child.kill('SIGTERM');
  } catch (e) { /* ignore */ }
  const deadline = Date.now() + 3500;
  const timer = setInterval(() => {
    let alive = false;
    try {
      process.kill(child.pid, 0);
      alive = true;
    } catch (e) {
      alive = false;
    }
    if (!alive || Date.now() > deadline) {
      clearInterval(timer);
      if (alive) {
        try { child.kill('SIGKILL'); } catch (e2) { /* ignore */ }
      }
    }
  }, 150);
}

function buildMenu() {
  const send = (js) => {
    if (mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.webContents.executeJavaScript(js).catch(() => {});
    }
  };
  // Windows：菜单条没有 macOS 的「应用菜单」概念，去掉 hide/hideOthers/unhide 等 mac 专有 role；
  // 「打开 Agent 会话」依赖 scripts/agent-web.sh（Windows 没有），Windows 上不显示。
  const isWin = process.platform === 'win32';
  const template = [
    {
      label: 'PhoneCtl',
      submenu: [
        ...(isWin ? [] : [{ label: '打开 Agent 会话', click: () => openAgentWindow(agentEntryUrl()) }]),
        { label: '关于', click: () => send("document.getElementById('aboutBtn') && document.getElementById('aboutBtn').click()") },
        ...(SHOW_WEB_WINDOW ? [{ label: '新建 Web 自动化窗口', click: () => openWebAutomationWindow() }] : []),
        { label: 'AI 设置', click: () => send("document.getElementById('llmSettingsBtn') && document.getElementById('llmSettingsBtn').click()") },
        { label: '在浏览器打开', click: () => shell.openExternal(targetUrl) },
        { type: 'separator' },
        ...(isWin
          ? [{ role: 'quit', label: '退出 PhoneCtl' }]
          : [{ role: 'hide' }, { role: 'hideOthers' }, { role: 'unhide' }, { type: 'separator' }, { role: 'quit' }]),
      ],
    },
    {
      label: '编辑',
      submenu: [
        { role: 'undo' },
        { role: 'redo' },
        { type: 'separator' },
        { role: 'cut' },
        { role: 'copy' },
        { role: 'paste' },
        { role: 'selectAll' },
      ],
    },
    {
      label: '视图',
      submenu: [
        { label: '重新加载', accelerator: 'CmdOrCtrl+R', click: () => { if (mainWindow && !mainWindow.isDestroyed()) mainWindow.webContents.reload(); } },
        { role: 'toggleDevTools' },
        { type: 'separator' },
        { role: 'resetZoom' },
        { role: 'zoomIn' },
        { role: 'zoomOut' },
        { type: 'separator' },
        { role: 'togglefullscreen' },
      ],
    },
    { role: 'windowMenu' },
  ];
  Menu.setApplicationMenu(Menu.buildFromTemplate(template));
}

function setupDownloads() {
  // 网页里 downloadBlob（截图/文件）与 a[download] 都会触发；默认落到「下载」目录
  session.defaultSession.on('will-download', (event, item) => {
    const dir = app.getPath('downloads');
    let name = item.getFilename() || 'phonectl-download';
    let target = path.join(dir, name);
    let i = 1;
    while (fs.existsSync(target)) {
      const ext = path.extname(name);
      const base = name.slice(0, name.length - ext.length);
      target = path.join(dir, `${base} (${i})${ext}`);
      i += 1;
    }
    item.setSavePath(target);
    log(`下载保存到 ${target}`);
  });
}

let webAutoWindows = [];

/** 是否 app 自己的 Agent 会话入口（/agent/entry 或 /agent/...）。 */
function isAgentEntryUrl(url) {
  return typeof url === 'string' && (url.startsWith(BASE + '/agent/entry') || url.startsWith(BASE + '/agent/'));
}

/** 本机回环地址（Agent 会话 8830、OAuth 回调之类）。 */
function isLoopbackUrl(url) {
  try {
    const u = new URL(url);
    return (u.protocol === 'http:' || u.protocol === 'https:') && (u.hostname === '127.0.0.1' || u.hostname === 'localhost');
  } catch (e) { return false; }
}

/** 解析 Agent 会话入口：/agent/entry 会 302 到带 token 的 8830 地址；503 说明 agent-web 没起。 */
async function resolveAgentEntry(entryUrl) {
  try {
    const res = await fetch(entryUrl, { redirect: 'manual', signal: AbortSignal.timeout(5000) });
    const loc = res.headers.get('location');
    if (res.status >= 300 && res.status < 400 && loc) {
      return { ok: true, url: new URL(loc, BASE).toString() };
    }
    if (res.status === 503) {
      let msg = '';
      try { msg = (await res.text()).slice(0, 300); } catch (e) { /* ignore */ }
      return {
        ok: false,
        notRunning: true,
        error: 'Agent 会话服务（DSH Web）还没就绪。\n' + msg,
      };
    }
    return { ok: true, url: entryUrl };
  } catch (e) {
    return { ok: false, error: `无法访问 Agent 会话入口 ${entryUrl}: ${e && e.message ? e.message : e}` };
  }
}

/** 在 app 内打开 Agent 会话窗口（复用同一个窗口；外链仍走系统浏览器）。 */
async function openAgentWindow(entryUrl) {
  let r = await resolveAgentEntry(entryUrl);
  if (!r.ok && r.notRunning) {
    // 打包版：DSH Web 随包内置但懒启动（开机常驻几百 MB 不划算）→ 第一次点「Agent 会话」时拉起并等它就绪
    if (!ensureAgentService()) {
      r = { ok: false, error: 'Agent 会话服务启动失败：找不到边车运行时（resources/bin/phonectl）' };
    } else {
      log('Agent 会话服务未就绪，已拉起，等待入口…');
      const deadline = Date.now() + AGENT_START_WAIT_MS;
      while (Date.now() < deadline) {
        await sleep(600);
        r = await resolveAgentEntry(entryUrl);
        if (r.ok || !r.notRunning) break;
      }
      if (!r.ok) {
        let tail = '';
        try { tail = fs.readFileSync(agentServiceLog(), 'utf8').slice(-500); } catch (e) { /* ignore */ }
        r = { ok: false, error: `${r.error || 'Agent 会话服务还没就绪'}\n日志：${agentServiceLog()}\n${tail}` };
      }
    }
  }
  if (!r.ok) {
    log('Agent 会话不可用: ' + r.error);
    if (!NO_WINDOW) {
      dialog.showMessageBox({ type: 'info', title: 'Agent 会话未启动', message: 'Agent 会话服务还没启动', detail: r.error });
    }
    return;
  }
  // 每次点「Agent 会话」都重新开窗口（先关旧的）：
  // - /agent/entry 的跳转 URL 带一次性 token，复用旧窗口再 loadURL 可能已失效；
  // - 会话历史存在 DSH 服务端（左侧会话列表），关窗不丢对话；重开也能拿到最新 token / 最新前端 bundle。
  if (agentWindow && !agentWindow.isDestroyed()) {
    const old = agentWindow;
    agentWindow = null;
    try { old.close(); } catch (e) { /* ignore */ }
  }
  const win = new BrowserWindow({
    width: 1360,
    height: 920,
    minWidth: 1024,
    minHeight: 640,
    show: !NO_WINDOW,
    title: 'PhoneCtl Agent · 手机控制',
    backgroundColor: '#ffffff',
    webPreferences: {
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      webSecurity: true,
    },
  });
  agentWindow = win;
  const wc = win.webContents;
  wc.setWindowOpenHandler(({ url }) => {
    if (isAgentEntryUrl(url)) { openAgentWindow(url); return { action: 'deny' }; }
    if (isLoopbackUrl(url)) return { action: 'allow' };
    if (/^https?:\/\//i.test(url)) shell.openExternal(url);
    return { action: 'deny' };
  });
  wc.on('will-navigate', (ev, url) => {
    if (isLoopbackUrl(url)) return; // 8830 内部跳转 / 登录回调留在窗口里
    ev.preventDefault();
    if (/^https?:\/\//i.test(url)) shell.openExternal(url);
  });
  win.loadURL(r.url);
  win.on('closed', () => { if (agentWindow === win) agentWindow = null; });
  log('打开 Agent 会话窗口: ' + String(r.url).replace(/token=[^&]+/, 'token=***'));
}

/** 设备墙「Agent 会话」链接 / 菜单：在 app 内窗口打开（带当前 phone-ctl token）。 */
function agentEntryUrl() {
  const token = readToken();
  return `${BASE}/agent/entry` + (token ? `?token=${encodeURIComponent(token)}` : '');
}

/** 新建一个被 Web 自动化驱动的浏览器窗口（CDP 端口已开；侧边栏设备列表里会出现 web-<id>）。 */
function openWebAutomationWindow() {
  const win = new BrowserWindow({
    width: 1100,
    height: 800,
    title: 'PhoneCtl · Web 自动化浏览器',
    show: !NO_WINDOW,
    webPreferences: {
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      partition: 'phonectl-web-automation',
    },
  });
  win.loadURL('about:blank');
  win.on('closed', () => {
    webAutoWindows = webAutoWindows.filter((w) => w !== win);
  });
  webAutoWindows.push(win);
  return win;
}

function createWindow() {
  mainWindow = new BrowserWindow({
    width: 1280,
    height: 860,
    minWidth: 960,
    minHeight: 600,
    show: !NO_WINDOW,
    title: 'PhoneCtl',
    backgroundColor: '#0b0f17',
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      webSecurity: true,
    },
  });
  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    if (isAgentEntryUrl(url)) { openAgentWindow(url); return { action: 'deny' }; }
    if (url.startsWith('http://') || url.startsWith('https://')) shell.openExternal(url);
    return { action: 'deny' };
  });
  mainWindow.webContents.on('will-navigate', (ev, url) => {
    if (isAgentEntryUrl(url)) { ev.preventDefault(); openAgentWindow(url); return; }
    if (!url.startsWith(BASE)) {
      ev.preventDefault();
      if (url.startsWith('http://') || url.startsWith('https://')) shell.openExternal(url);
    }
  });
  mainWindow.loadURL(targetUrl);
  mainWindow.on('closed', () => {
    mainWindow = null;
    if (agentWindow && !agentWindow.isDestroyed()) agentWindow.close();
  });
}

async function boot() {
  const res = await startSidecar();
  if (!res.ok) {
    log(`启动失败: ${res.error}`);
    if (NO_WINDOW) {
      console.error(res.error);
      app.exit(1);
      return;
    }
    dialog.showErrorBox('PhoneCtl 启动失败', res.error);
    app.exit(1);
    return;
  }
  const token = readToken();
  targetUrl = token ? `${BASE}/?token=${encodeURIComponent(token)}` : `${BASE}/`;
  buildMenu();
  setupDownloads();
  createWindow();
}

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on('second-instance', () => {
    if (mainWindow) {
      if (mainWindow.isMinimized()) mainWindow.restore();
      mainWindow.show();
      mainWindow.focus();
    }
  });

  app.whenReady().then(boot);

  app.on('activate', () => {
    if (mainWindow === null && !quitting) {
      const token = readToken();
      targetUrl = token ? `${BASE}/?token=${encodeURIComponent(token)}` : `${BASE}/`;
      createWindow();
    }
  });

  app.on('window-all-closed', () => {
    app.quit();
  });

  app.on('before-quit', () => {
    quitting = true;
    stopAgentService();
    stopSidecar();
  });

  process.on('SIGTERM', () => app.quit());
  process.on('SIGINT', () => app.quit());
}
