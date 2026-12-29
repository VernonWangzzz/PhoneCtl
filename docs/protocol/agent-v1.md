# Agent RPC v1 协议（phone-ctl）

设备端 Agent（Android APK / iOS Agent / 后续鸿蒙与桌面）**主动**通过 WebSocket 连接控制面：

```
wss://<control-host>/agent/v2/ws?token=<PHONECTL_TOKEN>
```

- 单连接复用：JSON 文本消息（控制/事件）+ 二进制帧（截图/视频流，后续启用）。
- 所有 JSON 模型允许额外字段（向后兼容）。实现见 `phonectl/agent_protocol.py`。
- 旧 `/agent/ws`（`phonectl remote-connect`）保持兼容，不在此协议内。

## 1. 握手

1. 连接建立后 Agent 第一包必须发送 `hello`（文本 JSON）。
2. 控制面校验设备 id 唯一性后回 `hello_ack`；之后进入调用循环。
3. 首包不是 `hello` / 非法 JSON / 非对象 → 控制面回 `error` 并 close(1003)。
4. token 错误 → close(1008)。

```json
{
  "type": "hello",
  "agent_id": "android-R5CX00FAKE01",
  "name": "SM S931U",
  "version": "0.1.0",
  "devices": [{
    "id": "R5CX00FAKE01",
    "platform": "android",
    "name": "SM S931U",
    "model": "SM-S931U",
    "brand": "samsung",
    "os_version": "15",
    "width": 1080,
    "height": 2340,
    "modes": ["accessibility", "proxy", "shizuku"],
    "capabilities": ["node", "image", "ocr", "stream", "ime", "ui", "shell"]
  }],
  "capabilities": ["stream.h264", "js.rhino"],
  "js_runtime": "rhino",
  "meta": {"app_version": "1.0.0"}
}
```

响应：

```json
{"type": "hello_ack", "agent_id": "android-R5CX00FAKE01", "heartbeat_s": 15}
```

`device.id` 全局唯一，控制面据此把流程/AI/设备墙的调用路由到对应 Agent；同一 `device.id` 被新 Agent 注册时旧映射失效。

## 2. 通用消息

| type | 方向 | 字段 | 说明 |
|---|---|---|---|
| `hello` / `hello_ack` | Agent→C / C→Agent | 见 §1 | 握手 |
| `call` | C→Agent | `id, method, params, timeout_ms` | 控制面发起 RPC |
| `result` | Agent→C | `id, ok, data?, error?: {code, message, details}` | 与 call 的 `id` 对应；`ok=false` 时 `error` 必填（缺省补 `internal`） |
| `event` | Agent→C | `event, device_id?, payload` | 日志/进度/锁屏/权限缺失/脚本退出等 |
| `ping` / `pong` | 双向 | — | 心跳；控制面回 `pong` |
| `error` | 双向 | `error: {code, message, details}`, `id?` | 协议错误（未知 type/校验失败等） |

错误码（`ErrorCode`）：`bad_request`, `unauthorized`, `not_found`, `unsupported`, `permission_denied`, `device_offline`, `timeout`, `script_error`, `internal`。

## 3. RPC 方法（v1 最小集；后续里程碑扩展）

`params` 中对单设备 Agent 可省略 `device_id`；多设备 Agent 必填。控制面 `AgentRegistry.call_device()` 会自动注入 `device_id`。

| 方法 | params | 返回 data | 说明 |
|---|---|---|---|
| `device.info` | — | `DeviceDescriptor` | 设备信息/模式/能力（也可从 hello 缓存） |
| `device.screen_size` | — | `{width, height}` | 像素尺寸 |
| `device.observe` | — | `{width, height, screen_text?, nodes: [...], app?}` | 节点树观测（节点格式同 `Observation.nodes`） |
| `device.screenshot` | `{format?: "png"\|"jpeg", quality?}` | `{format, data_b64, width?, height?}` | 单帧截图（`AgentDriver` 用；后续可走二进制帧） |
| `device.repair` | `{rebuild?: bool}` | `{ok: bool}` | 修复/恢复采集与自动化服务 |
| `ui.tap` | `{x, y, norm?: bool}` | `{ok: true}` | 点按（默认归一化 0..1） |
| `ui.swipe` | `{x1, y1, x2, y2, duration_ms?, norm?}` | `{ok: true}` | 滑动 |
| `ui.text` | `{text}` | `{ok: true}` | 输入文本（IME/剪贴板） |
| `ui.press` | `{key}` | `{ok: true}` | 系统键（home/back/recents/enter/…） |
| `app.launch` | `{bundle}` | `{ok: true}` | 启动 App（Android package / iOS bundle id） |
| `stream.start` / `stream.stop` | `{fps?, max_size?, bit_rate?, format?}` | `{stream_id, fps, format, codec?}` | 后续：H.264/MJPEG 流；帧走二进制帧或 `event:frame` |
| `node.find` | `{selector: {...}, timeout_ms?}` | `{found, node?, confidence?}` | 节点查找（M15 选择器） |
| `node.wait` / `node.exists` | `{selector, timeout_ms?}` | `{found, node?}` | 等待出现/存在判断 |
| `vision.find_image` | `{template_b64, threshold?, roi?}` | `{found, x?, y?, confidence?}` | 找图（M15/M20） |
| `vision.find_color` | `{color, tolerance?, roi?, multi?}` | `{found, points?, ...}` | 找色/多点找色 |
| `vision.ocr` | `{roi?, lang?}` | `{blocks: [{text, box, confidence}]}` | OCR（设备端/控制面服务） |
| `vision.detect` | `{roi?, model?, threshold?}` | `{objects: [{label, box, confidence}]}` | YOLO 检测 |
| `shell.exec` | `{cmd, timeout_ms?}` | `{code, stdout, stderr}` | 需对应模式权限 |
| `app.openUrl` | `{url}` | `{ok: true}` | 打开 URL / URL Scheme（`Intent.ACTION_VIEW`） |
| `clipboard.set` / `clipboard.get` | `{text}` / `{}` | `{ok}` / `{ok, text}` | 剪贴板写入/读取（真机实测可读写中文） |
| `gallery.push` | `{filename?, mime?, data_b64}` | `{ok, uri, display_name, mime, size}` | 图片写入系统相册（MediaStore，`Pictures/phonectl`，≤12MB，Android 10+ 免存储权限） |
| `file.list` / `file.push` / `file.pull` / `file.delete` | `{path?, recursive?}` / `{path, data_b64}` / `{path}` / `{path, recursive?}` | `{ok, base, path, entries:[{name,path,is_dir,size,mtime_ms}]}` / `{ok, path, size, dir}` / `{ok, path, size, data_b64}` / `{ok, path, deleted}` | 通用文件（App 专属外置目录 `files/phonectl`，无需存储权限；单文件 ≤16MB；禁止 `.`/`..`/越界路径；`file.list` 返回相对路径） |
| `script.load` / `script.start` / `script.stop` / `script.status` | `{script_id, source?, params?}` | `{script_id, state, pid?}` | JS 脚本生命周期（M15/M17） |
| `ime.set` / `ime.candidates` | `{text?}` | `{ok, candidates?}` | 自定义输入法（M16） |
| `ui.float.show` / `ui.float.hide` | `{html? / layout?}` | `{ok}` | 悬浮窗/模板 UI（M16） |

所有调用失败返回 `{ok:false, error:{code, message, details?}}`；未知方法返回 `unsupported`；无权限返回 `permission_denied`。

### 3.1 JS 脚本生命周期与事件（已落地：Android Agent Rhino）

| 方法 | params | 返回 data | 说明 |
|---|---|---|---|
| `script.load` | `{script_id, source, params?, timeout_ms?}` | `{ok, script_id}` | 载入脚本源码（默认 `timeout_ms=0` 不限时，可设超时） |
| `script.start` | `{script_id, params?}` | `{ok, script_id, state: "running"}` | 独立线程执行；可覆盖 params；同一脚本同时只允许一个运行实例 |
| `script.stop` | `{script_id}` | `{ok, script_id, was_running}` | 置取消标记，Rhino 指令回调中断纯 JS 循环 |
| `script.status` | `{script_id}` | `{script_id, loaded, state, running, result?, error?, duration_ms}` | state ∈ `idle/running/finished/stopped/error/unknown` |
| `script.list` | — | `{scripts: [...]}` | 所有已加载脚本状态 |

- 脚本全局对象 `params`（JSON 解析后的对象）；`device.log(line)` 发事件 `event:log`（payload `{line, script_id}`）；`device.tap/swipe` 走无障碍手势。
- 生命周期事件：`script.started`（payload `{script_id}`）、`script.exit`（payload `{script_id, status, result, error?, duration_ms}`）。
- 控制面事件查询：`GET /agents/{agent_id}/events?event=log&limit=50`（limit 1..500，按事件名可选过滤）。
- 真机验证：`s-add`（`params.a*2` + 两条 `device.log`）→ finished result 42，log/exit 事件均带 script_id；`s-loop`（`while(true){}`）→ stop 后 stopped（duration 317ms）；`s-err`（`throw new Error('boom')`）→ error `JavaScriptException: Error: boom (main.js#1)`。
- 控制面 HTTP 封装（需 token）：
  - `POST /agents/{agent_id}/scripts/run` body `{source?, script_id?, params?, timeout_ms?, wait_s?, encrypt?}`：load(可选；`encrypt=true` 时源码 AES-256-GCM 加密为 `PCE1:` 密文，密钥取 `PHONECTL_SCRIPT_KEY`) → start → 最多等 `wait_s`（默认 10s）→ 返回 `{script_id, state, running, result, error, duration_ms, logs, events}`（logs/events 过滤本次 script_id 且 ts>=开始时间）
  - `GET /agents/{agent_id}/scripts`（列表）、`GET /agents/{agent_id}/scripts/{script_id}`（状态）、`POST /agents/{agent_id}/scripts/{script_id}/start`、`POST /agents/{agent_id}/scripts/{script_id}/stop`
  - `GET /agents/{agent_id}/events/stream`（SSE）：只推连接之后的新事件，每条事件有单调递增 `id`；`data:` 为事件 JSON（`{id, ts, event, device_id, payload}`），`ping=15s` 保活。
- CLI：`PHONECTL_TOKEN=... phonectl js --source "console.log('hi'); params.x*3" --params '{"x":14}'` / `--file script.js` / stdin / `--script-id` / `--encrypt`（需控制面 `PHONECTL_SCRIPT_KEY` 与 APK `-PphonectlScriptKey` 一致）；打印 `[log]`、`state=... duration_ms=...`、`result:`；state=finished 返回码 0。真机实测：内联脚本 `cli-js` → 42（30ms）；stdin 脚本 → `ok`（31ms）；`while(true){}` `--wait-s 1` 返回 running，随后 `/scripts/cli-loop/stop` → stopped（1315ms）。
- 脚本加密：`phonectl/script_crypto.py`（AES-256-GCM，格式 `PCE1:` + base64(nonce||ciphertext||tag)，密钥 `SHA-256(secret)`）；Android `ScriptCrypto.kt` 解密，`ScriptManager.load` 自动识别 `PCE1:`；APK 需以 `-PphonectlScriptKey=<secret>` 构建（`make_variant.py --script-key` 或环境变量）。真机：加密下发 `enc-live` → result 42；错误密钥 `script.load` → `502 bad_request 脚本解密失败（密钥不匹配或密文被篡改）`。

### 3.2 JS 设备 API（Rhino 桥 + 全局便捷函数）

`device` 是 Java 桥对象（`AgentJsHost`），同时 `JsRuntime` 注入全局便捷函数（选择器可直接传 JS 对象，内部 `JSON.stringify`）：

| JS | 说明 |
|---|---|
| `device.tap(x,y)` / `device.swipe(x1,y1,x2,y2)` / `device.longTap(x,y,durationMs)` | 归一化坐标手势（无障碍 `dispatchGesture`） |
| `find(selector, timeoutMs?)` / `waitFor(selector, timeoutMs=6000)` | 轮询节点：返回 `{type,label,name,value,rect,clickable,enabled,visible}` 或 `null`；`timeoutMs=0` 只查一次 |
| `click(selector, timeoutMs=3000)` | 命中选择器后点节点中心（失败返回 false，不盲点） |
| `clickText(text, timeoutMs=6000)` / `waitText(text, timeoutMs=6000)` | 按文字精确优先、其次包含；`waitText` 只等待不点击 |
| `text(str)` | 输入文本：`ACTION_SET_TEXT`，失败回退剪贴板 + 聚焦节点 `ACTION_PASTE` |
| `press(key)` | home/back/recents/notifications/quick_settings |
| `launch(pkg)` / `currentPackage()` | 启动 App / 当前窗口包名 |
| `setClipboard(s)` / `getClipboard()` / `openUrl(url)` / `pushGallery(filename, mime, b64)` | 剪贴板读写、打开 URL Scheme、写入相册（桥接 `DeviceBridge`） |
| `filePush(path, b64)` / `filePull(path)` / `fileList(path?)` / `fileDelete(path)` | 通用文件读写/列目录/删除（根 `files/phonectl`；`fileList` 返回数组 `{name,path,is_dir,size,mtime_ms}`；`filePull` 返回 base64） |
| `sleep(ms)` | 阻塞等待（上限 60s） |
| `screenText()` / `console.log(...)` / `device.log(...)` | 当前屏幕文本 / 日志 → `event:log` |
| `findColor(color, tolerance?, roi?)` / `findMultiColor(colors, tolerance?, roi?)` | 设备端屏幕找色/多点找色；返回 `{found, x, y, nx, ny, color, took_ms}` 或 `null`；`roi=[x,y,w,h]`（像素）；`colors=[{dx,dy,color,tolerance?}]` 首点为锚点 |
| `clickColor(color, tolerance?, roi?)` | 找到即点命中点（归一化），找不到返回 false |
| `showFloat(text, title?, buttons?)` / `updateFloat(text)` / `hideFloat()` | 悬浮窗显示/更新/隐藏（需 `SYSTEM_ALERT_WINDOW`；原生可拖动深色面板；`buttons=[{id,text}]` 渲染可点击按钮，点击发 `ui.float.click` 并默认隐藏） |
| `showHtml(html, title?, width?, height?)` | WebView HTML 模板悬浮窗；页面内 `phonectl.emit(event, data)` 发 `ui.float.event`，`phonectl.close()` 关闭 |
| `toast(text)` | 系统 Toast |
| `ocr(lang?)` / `ocrText(lang?)` | 控制面反向 OCR（macOS Vision，默认 `zh-Hans,en-US`）；返回 `[{text, confidence, bbox:{x,y,w,h}}]` / 拼接文本 |
| `findImage(templateB64, threshold?, roi?)` | 控制面 OpenCV `matchTemplate` 多尺度找图；返回 `{found, score, x, y, w, h, rect, nx, ny, scale}` 或 `null` |

- 选择器字段：`text / textContains(别名 contains / text_contains) / textMatches(别名 regex / text_matches) / desc(别名 descContains) / id / className(别名 class) / clickable / enabled / visible / excludeText`。
- 真机验证：`s-ui` = `press('home') → sleep → launch('com.android.settings') → waitText('关于手机') → find({contains:'关于手机'}) → clickText('关于手机') → waitText('Galaxy S25')`，1.76s 全部 true，`currentPackage()=com.android.settings`；`s-input` = 返回设置根页 → `clickText('搜索设置') → text('蓝牙')`，屏幕搜索结果含 12 条「蓝牙」相关项（2.46s）。

### 3.3 自定义输入法 IME（Android `ImeService`）

- 无键盘 UI 的 `InputMethodService`（`onEvaluateInputViewShown=false`），提供 `currentInputConnection.commitText` / `deleteSurroundingText`；`typeText` 顺序：`ACTION_SET_TEXT` → 自定义 IME `commitText` → 剪贴板 + `ACTION_PASTE`。
- 启用（adb，一次性）：`adb shell ime enable io.phonectl.agent/.ImeService && adb shell ime set io.phonectl.agent/.ImeService`；恢复：`ime set com.samsung.android.honeyboard/.service.HoneyBoardService`（或原输入法）+ `ime disable io.phonectl.agent/.ImeService`。
- RPC：
  - `ime.status` → `{service_alive, has_connection, selected}`
  - `ime.commit {text}` → `{ok:true}`（无焦点/未选中返回错误）
- 真机验证：切到「设置 → 搜索」输入框，`ime.status` → `service_alive=true, has_connection=true, selected=io.phonectl.agent/.ImeService`；`ime.commit {"text":"NFC"}` 后屏幕出现 NFC 搜索结果（8 个，含 NFC 和非接触式支付/悬浮窗/NFC 服务等），随后已切回原 Samsung 输入法。

### 3.4 设备端找色 / 多点找色（`ColorMatcher`，无障碍截图）

- 纯 Kotlin 扫描 `AccessibilityAgent.grabBitmap()`（1.2s 缓存同一张无障碍截图）的 ARGB 像素：颜色 `#RRGGBB`，容差为 RGB 各通道绝对差 ≤ tolerance（0..255）。
- RPC：
  - `vision.findColor {color, tolerance?, roi?: [x,y,w,h]}` → `{found, x?, y?, nx?, ny?, width?, height?, color, took_ms}`
  - `vision.findMultiColor {colors: [{dx, dy, color, tolerance?}], tolerance?, roi?}` → 同上 + `points`（首点为锚点，命中后逐点校验偏移与颜色）
- JS 便捷函数：`findColor(color, tolerance=12, roi?)` / `findMultiColor(colors, tolerance=12, roi?)` 找不到返回 `null`；`clickColor(color, tolerance?, roi?)` 命中即点。
- 真机验证（设置搜索页 1080×2340）：截图采样 `#F1F0F7` → `vision.findColor tolerance=0` 返回 `{found:true,x:0,y:280,nx:0,ny:0.1197}`，RPC 54ms / 设备扫描 31ms，命中像素颜色一致；`#FF00FF tolerance=0` → `found:false, took_ms=24`；ROI `[700,1400,380,900]` → 命中 `(700,1400)`；两点找色 `[{0,0,#F1F0F7},{20,0,#F1F0F7}]` → found `(0,280)`，28ms；JS 脚本 `findColor` 带 ROI `[600,500,200,200]` → `[600,500]`、absent → null、multi → `[0,280]`（脚本 156ms）。

### 3.5 悬浮窗 / Toast（`OverlayManager`）

- 原生 `WindowManager` overlay（`TYPE_APPLICATION_OVERLAY`、不可聚焦、半透明深色圆角卡片：标题 + 文本、可拖动）；需 `SYSTEM_ALERT_WINDOW`。
- 权限申请：`adb shell appops set io.phonectl.agent SYSTEM_ALERT_WINDOW allow`（或 `am start -n io.phonectl.agent/.MainActivity -a io.phonectl.agent.REQUEST_OVERLAY` 打开系统授权页手动允许）。
- RPC：
  - `ui.float.show {title?, text, x?, y?, buttons?: [{id, text}], hide_on_click?}` → `{ok, showing, buttons}`（无权限返回 `permission_denied`）
  - `ui.float.update {text}` → `{ok, showing}`（未显示时 ok=false）
  - `ui.float.hide` → `{ok, was_showing, showing}`
  - `ui.float.html {html, title?, width?, height?, x?, y?, focusable?}` → `{ok, showing, mode:"html"}`：WebView 悬浮窗（JS 开启/domStorage；`width/height` 为 **dp**，默认 720×480 dp，Agent 端按 density 换算为物理像素并限制在屏幕宽度/82% 高度内；`x/y` 为物理像素，默认 80/400；`focusable=true` 时去掉 FLAG_NOT_FOCUSABLE 以支持输入框；内联 HTML，禁用 file 访问/混合内容）
  - `ui.toast {text}` → `{ok}`
- HTML 模板 JS 桥：`phonectl.emit(event, data)` → 控制面事件 `ui.float.event`（payload `{event, data}`）；`phonectl.close()` 关闭悬浮窗。
- JS：`showFloat(text, title?, buttons?)` / `updateFloat(text)` / `hideFloat()` / `toast(text)`。
- 交互：只标题栏可拖动；按钮点击发事件 `ui.float.click`（payload `{button_id, text}`）；`hide_on_click=true` 点击后自动隐藏（JS `showFloat(..., buttons)` 默认点击自动隐藏）。
- 真机验证：
  - `appops set ... SYSTEM_ALERT_WINDOW allow` 后 `ui.float.show` → 200 `showing:true`，`dumpsys window windows` 出现 `Window{... io.phonectl.agent} appop=SYSTEM_ALERT_WINDOW`；`ui.float.update` ok；`ui.float.hide` 后窗口消失（`Window{.*io.phonectl.agent}` 计数回到 0）；JS 脚本 `showFloat → sleep → updateFloat → hideFloat → toast` 全 true。
  - 交互模板：`ui.float.show {title:"交互模板", text:"是否继续执行？", x:80, y:400, buttons:[{id:"ok",text:"确定"},{id:"cancel",text:"取消"}], hide_on_click:true}` → 200 `{showing:true, buttons:2}`；截屏识别蓝色按钮（#2563EB）像素簇 `(116..256)` / `(281..420)`，adb 点击按钮中心 `(186,603)` 后事件 `ui.float.click {button_id:"ok", text:"确定"}` 入库，窗口计数归 0；JS `showFloat(text,title,buttons)` → true，`hideFloat` → true。
  - HTML 模板：`ui.float.html {html, width:720, height:480, x:80, y:360}`（深色卡片 + 绿色按钮 #22C55E，点击执行 `phonectl.emit('choose', JSON.stringify({value:'A'})); phonectl.close()`）→ 200 `{showing:true, mode:"html"}`；截屏定位绿色按钮 bbox `(134,727)-(421,884)`，adb tap `(277,805)` 后事件 `ui.float.event {event:"choose", data:"{\"value\":\"A\"}"}` 入库，且 `phonectl.close()` 使窗口计数归 0；JS `showHtml(html,"JS HTML",500,300)` → true，`hideFloat` → true。

### 3.6 Agent → 控制面反向 RPC 与视觉桥（OCR / findImage）

- 同一 WS 反向复用 `call` / `result` 消息：Agent 发 `{"type":"call","id":"agent-N","method":"vision.ocr|vision.findImage","params":{...},"timeout_ms":...}`，控制面执行后回 `{"type":"result","id":"agent-N","ok":true,"data":{...}}`。
- 控制面 `AgentRegistry.set_server_handler(handler)`：`handler(agent_id, method, params)` 异步执行；异常按类型映射（PermissionError→permission_denied / ValueError→bad_request / KeyError→not_found / 其他→internal）；未实现返回 `unsupported`。
- `vision.ocr`：Agent 无障碍截图 → JPEG q85 base64 → 控制面 `phonectl.perceive.ocr.recognize`（macOS Vision，参数 `languages` 默认 `zh-Hans,en-US`）→ `{blocks:[{text,confidence,bbox}], count, took_ms}`。
- `vision.findImage`：Agent 截图 + 模板 base64 → OpenCV `matchTemplate`（0.8/0.9/1.0/1.1/1.25 多尺度，阈值默认 0.8，可选 `roi` 像素裁剪）→ `{found, score, x, y, w, h, rect, nx, ny, nx/ny 归一化中心, scale, took_ms}`。**纯色/近似纯色模板（std<2）直接拒绝**：`TM_CCOEFF_NORMED` 对常量模板会出现 1.0 假阳性（已实测）。
- RPC：`vision.ocr {lang?, timeout_ms?}`、`vision.findImage {template_b64, threshold?, roi?, timeout_ms?}`。
- 并发坑：Agent 的 `handleCall` 不能跑在 OkHttp 回调线程上——`vision.*` 反向调用需要等 `result`，阻塞同一回调线程会死锁到超时（实测 RPC 25s 超时，但脚本线程调用正常）→ 每个 call 起独立线程处理。
- 真机验证：
  - `vision.ocr`（主界面）→ 200，wall **388ms**，控制面 OCR 293ms，返回 4 blocks（`2:51$②1` / `phone-ctl Agent` ×2 / `未启动`），置信度 1.0/0.5/0.3
  - `vision.findImage`：截屏裁标题区域 `[40,140,480,100]`（灰度 std 67.3）→ `found:true, score:0.9993, x:40, y:140, w:480, h:100, scale:1, took_ms:79`，wall 146ms
  - JS 脚本 `ocr()` 返回 4 blocks；`findImage(tpl,0.8)` 返回 `{x:40,y:140,w:480,h:100,score:0.9993,nx:0.2593,ny:0.0812}`
  - 纯色模板 → 502 `找图失败: 模板缺少纹理（纯色/近似纯色无法匹配）`

## 4. 二进制帧（16 字节对齐 → 实际 20 字节头）

用于后续高帧率流/截图传输（`FramePump` 仍可用 RPC `device.screenshot` 兼容）：

```
偏移  长度  类型  字段
0     1     u8    kind: 1=JPEG, 2=PNG, 3=H264, 4=H264_CONFIG
1     1     u8    flags: bit0=keyframe, bit1=config
2     2     u16   reserved
4     4     u32   width
8     4     u32   height
12    4     u32   seq（每帧递增）
16    4     u32   size（payload 字节数）
20    size  bytes payload
```

- 总长度必须等于 `20 + size`；`size` 上限 16 MiB（可在解包时缩小）。
- 位图帧（JPEG/PNG）payload 即完整图片；H.264 帧为 Annex-B（含 SPS/PPS 时 `flags` 带 `CONFIG`）。

### 4.1 当前落地：Android Agent MediaProjection → H.264 → 控制面 ffmpeg → JPEG

- Agent 通过 `MediaProjection` + `MediaCodec` Surface 编码 H.264（宽 540 等比缩放、4Mbps、15fps、I 帧间隔 1s、`KEY_REPEAT_PREVIOUS_FRAME_AFTER=100ms`、`KEY_PREPEND_HEADER_TO_SYNC_FRAMES=1` 让每个 IDR 前带 SPS/PPS），每个输出 buffer 发一个二进制帧：配置帧 `kind=4/flags=2`，普通帧 `kind=3`，关键帧 `flags=1`。
- 控制面 `/agent/v2/ws` 用 `ws.receive()` 同时接收文本/二进制；`AgentRegistry.handle_binary()` 把 `kind=3/4` 喂 `phonectl/agents/stream.py::H264JpegDecoder`（ffmpeg 低延迟解码最新 JPEG），`kind=1` JPEG 直存。
- ffmpeg 参数：`-probesize 4096 -analyzeduration 0 -threads 1 -f h264 -i pipe:0` + `FFMPEG_OUT_ARGS`（`-fps_mode passthrough`、full range、`-q:v 4`、`-flush_packets 1`）。**不要用 `-probesize 32`**：控制面重启后从 GOP 中间接入时解复用器会错位（`Invalid pts` / 只解出几帧后退出）。
- `AgentDriver.screenshot_jpeg()` 优先取 `registry.stream_frame()` 的解码帧；静态画面超过 3s 无新流帧时回退 `device.screenshot` RPC（1s 缓存），设备墙 `FramePump` 仍按 `stream_fps` 拉取。
- 诊断：`GET /debug/agents/stream`（`binary.frames/bytes/last_age_s` + 每设备解码器 `seq/age_s/error`）。
- Android 端授权：`am start -n io.phonectl.agent/.MainActivity -a io.phonectl.agent.REQUEST_STREAM` 弹系统录屏框；Samsung Android 15 需在 Spinner 选「整个屏幕」再点「开始」；`AgentService` 先 `startForeground(..., SPECIAL_USE|MEDIA_PROJECTION)` 再 `getMediaProjection()`。
- 实测（SM S931U / Android 15）：设置页 fling 5s **52 帧**（0.06–0.08s/帧 ≈14–16fps，JPEG 均 ~34KB）；控制面重启后下一个 SPS/PPS+IDR 恢复 H.264 流；静态画面首帧 0.18s（RPC 兜底）。

## 5. 心跳与清理

- 任一端可发 `ping`，对方立即回 `pong`。
- 建议 Agent 每 15s 发一次 `ping`；控制面无消息 60s 关闭连接；Agent 断线指数退避重连（1s→30s）。
- 控制面在连接断开时：移出注册表、解除设备映射、所有 pending 调用立即以 `AgentOfflineError` 失败。
- 一设备同一时刻只允许一个占用者（沿用 `DevicePool.acquire` lease 规则）。
