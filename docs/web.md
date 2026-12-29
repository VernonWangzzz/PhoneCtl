# 设备墙 Web（多设备投屏 + 同步操作）

`phonectl serve` 后打开 `http://127.0.0.1:8840/?token=<PHONECTL_TOKEN>`（token 也可不带、在页面上方输入）。

## 功能

- **设备宫格**：每台设备一张卡，画面走 `GET /devices/{id}/stream` 的 MJPEG（`multipart/x-mixed-replace`，默认 **15 fps**，`PHONECTL_STREAM_FPS` 可调）。同一设备的多个订阅者共享一份抓帧（`phonectl/stream.py` 的 `FramePump`，无订阅 5s 后自动停）。
  - 实际帧率：**iPhone 16 Pro 走 WDA 自带 MJPEG 流**（`phonectl/devices/wda_stream.py`，设备 9100 端口 / `screen-stream.mjs` / `PHONECTL_IOS_STREAM_QUALITY=fast`）首帧 ~2s 后，**滑动时实测 ≈11 fps（中位 0.07s/帧，p90 0.08s）**，帧 422×918 ≈55-62KB；**Android SM S931U 走 scrcpy-server 的 H.264 流**（`phonectl/devices/scrcpy_stream.py`：官方 `scrcpy-server-v5.1` + `raw_stream=true` → ffmpeg → MJPEG，`PHONECTL_ANDROID_STREAM_BACKEND=scrcpy` 默认，`screenrecord` 保留为回退）滑屏时实测 **≈14–16 fps（0.06–0.07s/帧连续，滑动命令结束→画面变化 0.11s）**，帧 540×1170 ≈18-53KB，首帧 1.08s；ffmpeg 低延迟参数 `-probesize 32 -analyzeduration 0 -threads 1` + full range 转换；流不可用/ffmpeg 缺失自动回退 raw screencap（≈1.2-1.4 fps）。
  - **帧去重**：`FramePump` 只在画面字节变化时推进 version/推送；Android 流有帧时绝不再抓 raw screencap（避免抢 adb 带宽拖慢编码器），只在首帧/流报错时兜底。
  - **性能坑（已修）**：`CompositeDriver._for` 原来每帧都跑 `list_devices()`（每帧 fork `xcrun devicectl`/`adb devices` 子进程 ~0.1-0.2s），把两端推流都压到 ~5-8 fps；改为设备→驱动路由缓存后恢复到 11-15 fps 级。`GET /debug/pumps` 可看每个 pump 的 interval/frames/version/subs/error。
  - **断流/锁屏兜底**：stream 端点没有首帧且抓帧报错时直接返回 `503 + detail`（不再开一条永远没帧的黑屏 MJPEG）；前端每 **3s** 轮询 `/devices`，`locked/offline/needs_repair` 在画面上盖遮罩（保留最后一帧，不黑屏）并给重试按钮；`img.onerror` 2.5s 自动重连，恢复后 `onload` 自动清除遮罩。
- **状态徽标**：`就绪 / 运行中 / 已锁屏（请解锁并保持亮屏）/ 离线 / 需修复（WDA）`；锁屏卡片给出解锁提示。
- **点按**：点某台画面 = 只点这台（按 `object-fit: contain` 映射回设备归一化坐标）；**按住拖动 = 滑动**（pointerdown/pointerup，位移 <8px 当点按；滑动时长取真实拖动 ms 但**上限 800ms**，避免慢拖松手后设备慢慢滑一段显得卡）；点 «同步模式» 并勾选多台后再点/拖画面 = `POST /groups/adhoc/actions` 广播到所有勾选设备（随机错峰 `jitter_ms=300`，逐台返回成功/失败；tap 与 swipe 都支持）。
- **录制**：`POST /devices/{id}/swipe` 在录制中会按方向记成 `swipe up/down/left/right`（按位移主轴判断）。
- **流程面板**：列出 `profiles/flows.json`，点「运行」对当前选中的第一台设备跑，右侧轮询显示 run 状态。

## HTTP 接口（均需 `X-PhoneCtl-Token`）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/devices` | 设备列表（含 state） |
| GET | `/devices/{id}/stream` | MJPEG 实时流（`--frame` 边界） |
| GET | `/devices/{id}/screenshot` | 单帧 PNG/JPEG |
| POST | `/devices/{id}/tap` `{x,y,norm}` | 单台点按 |
| POST | `/groups/{name}/actions` `{device_ids,action,params,jitter_ms}` | 同步动作广播（tap / swipe / type） |
| POST | `/groups/{name}/scripts/run` `{device_ids?,source?,script_id?,params?,wait_s,encrypt?,jitter_ms?,max_workers?}` | 群控批量脚本（同 `script_id` 并发下发多台 Agent，逐台返回 state/result/logs；`device_ids` 空=全部在线 Agent；非 Agent/离线计入 failed） |
| POST | `/groups/{name}/scripts/stop` `{device_ids?,script_id}` | 群控批量停止 |
| GET | `/groups` | 读取设备别名 `aliases` 与持久化分组 `groups`（`data_root/groups.json`） |
| PUT | `/groups/{name}` `{device_ids, append?}` | 保存/覆盖（或追加）分组，分组名允许字母数字中文短横线，1–32 字 |
| DELETE | `/groups/{name}` | 删除分组 |
| PUT | `/devices/{id}/alias` `{alias}` / DELETE | 设置/清除设备别名（≤40 字）；`GET /devices` 返回 `alias` 字段 |
| POST | `/groups/{name}/run` `{device_ids,flow,vars,jitter_ms}` | 同步跑完整流程 |
| POST | `/flows/{name}/run` | 异步起一条 run（返回 run_id） |
| GET | `/runs/{id}`、`/runs/{id}/events`(SSE)、`/runs/{id}/report.md` | 运行状态 / 事件流 / 报告 |

## 录制与流程编辑

- 顶栏「● 录制」→ `POST /record/start`；录制期间点按画面 / `POST /devices/{id}/tap-text` / 输入 / observe 自动写进步骤（按文本点记 `tap <label>`，坐标点记 `tapxy x y` 像素）；「■ 停止录制」弹出流程名 → `POST /record/stop`，写 `profiles/<name>.json` 并刷新流程列表（空录制返回 400）。
- 流程卡片「编辑」→ `GET /flows/{name}` 取出原始 JSON 到侧栏 textarea；「校验」走 `POST /flows/validate`（复用 `parse_flow` 白名单/变量校验），「保存」走 `POST /flows/save`（保存前必过校验），保存后立即可「运行」。
- 单独按文字点按的 HTTP 接口：`POST /devices/{id}/tap-text` `{target, by}`（定位失败 503/不点）。

## JS 脚本面板 + 实时事件 SSE

- 侧栏新增「JS 脚本（Agent）」：Agent 下拉（来自 `GET /agents`，显示在线/离线，自动刷新 8s）、源码 textarea、`params` JSON 输入、运行/停止/清空日志按钮、状态行、日志 `<pre>`。
- 运行走 `POST /agents/{agent_id}/scripts/run {source, params, wait_s:10}`；状态行显示 `script_id · state · duration_ms · result`；日志来自 `GET /agents/{agent_id}/events/stream`（SSE，`EventSource`，token 走查询串），按事件 `id` 去重；`run` 返回后再拉一次 `/agents/{id}/events` 补齐快速脚本可能错过的 SSE 帧。
- 日志格式：`▶ 开始 <sid>`、`[log] <line>`、`■ 结束 <sid> · status=... · Nms · result=...`、`🖱 悬浮窗按钮/事件 ...`；停止按钮调用 `POST /agents/{id}/scripts/{sid}/stop`。
- 事件编号：`AgentRegistry` 给每条事件分配单调递增 `id`（`itertools.count`），SSE 端点连接时记录当前最大 id，只推更大的新事件，避免重复/漏推。
- 实测：
  - SSE（httpx 流）：连接后触发 `console.log('sse-log-1'); console.log('sse-log-2'); 123` → 依次收到 `(1,script.started)`、`(2,log,sse-log-1)`、`(3,log,sse-log-2)`、`(4,script.exit,finished)`
  - **headless Chrome + CDP（隔离 profile）**：打开 `/?token=…` → Agent 下拉出现 `samsung SM-S931U · 在线`；填源码 `console.log('web-sse-log'); params.a + 1`、params `{"a":41}` → 点「运行」→ 状态行 `run-2541a8bf · state=finished · 28ms · result=42`；日志：`▶ 开始 run-2541a8bf` / `[log] web-sse-log` / `■ 结束 run-2541a8bf · status=finished · 28ms · result=42`
  - Python 全量 244 passed（新增事件 id 单调测试）

## H5 UI 设计器

- 入口：设备墙顶栏「UI 设计器」链接或 `http://127.0.0.1:8840/designer?token=…`；页面 `web/designer.html`，GrapesJS 0.21.13 本地 vendored（`web/vendor/grapesjs/`，BSD-3-Clause），Monaco 0.52.2 从 jsDelivr CDN 加载（8s 超时降级为 textarea，失败仅影响代码高亮不阻塞设计）。
- 布局：顶栏模板选择/删除、名称、宽高(dp)、目标设备、保存模板、导出 HTML、推送真机、隐藏悬浮窗；左侧 10 个组件块（按钮/次按钮/标题/文本/输入/下拉/复选/列表项/图片/卡片）拖入画布；中间手机预览画布（GrapesJS device: 360×640 / 600×800 / 自适应）；右侧 HTML/CSS/JS 标签 +「应用源码」（Ctrl/Cmd+Enter）+ 样式/属性面板。
- 内置模板 5 个：登录表单、列表选择、确认弹窗、设置表单、状态面板；统一事件委托脚本：点击带 `data-action="名称"` 的元素 → 收集所有 `[name]` 输入（checkbox 取 checked）与 `data-value`/文本 → `window.phonectl.emit(名称, JSON.stringify(payload))`；`phonectl.close()` 关闭悬浮窗。
- 保存/读取：`GET /ui-templates`、`GET /ui-templates/{id}`、`POST /ui-templates`（`{id?,name,html,css,js,width,height}`）、`DELETE /ui-templates/{id}`；存储在 `data_root/ui_templates/<id>.json`，id 白名单 `[A-Za-z0-9][A-Za-z0-9_-]{0,63}` 防路径穿越；`/designer` 与 `/web/*` 免 token（与设备墙一致，API 仍需 token）。
- 真机实测（SM S931U / Android 15，headless Chrome 隔离 profile 驱动设计器）：
  - 页面就绪：GrapesJS 对象加载、10 个 block、Monaco 就绪（2.7s 内）、画布默认登录模板 1 个根组件；CSS 标签得到 `editor.getCss()` 字符串（修复早期误用 `getStyle()` 返回数组导致保存 422 的问题）、HTML/CSS/JS 源码应用与回读通过
  - 修改画布 → 保存 `设计器测试模板` → 生成 `tpl-9c1bf3d6`（css 2649 字节）；下拉重新选中能回还原 HTML/JS；导出 HTML 2985 字节含 `<style>`、`pc-card{`、`data-action="go"`、JS 脚本
  - 真机推送 `确认弹窗`（`ui.float.html`）→ `{ok:true, showing:true, mode:"html"}`；修复 `OverlayManager.showHtml` 把 width/height 按 dp 换算并限制在屏幕内（之前按物理像素导致 3x 设备内容被裁切）后，截屏确认卡片/两个按钮完整显示；adb tap `确认 (556,882)` → 事件 `ui.float.event {event:"confirm", data:'{"inputs":{},"value":"确认"}'}`；tap `取消 (556,1044)` → `{event:"cancel", ...}`；`ui.float.hide` 后窗口列表仅剩主 Activity
  - Python 单测 `tests/test_ui_templates.py` 4 个（存储/路径穿越/API CRUD/页面与静态资源），全量 256 passed
- 已知限制：Monaco 依赖公网 CDN（离线自动降级 textarea）；设计器暂未实现拖拽事件绑定器（用 HTML 源码里加 `data-action` + JS 模板脚本）；尚未做「导出工程/直接打包 APK」与模板市场。

## 群控脚本面板 + 中控桥接

- 设备墙侧栏新增「群控脚本（勾选设备）」：源码 textarea、params JSON、加密勾选、`群控运行` / `全部停止`、状态行和每台设备结果 `<pre>`（agent_id · state · ms · result · logs）。
- 运行走 `POST /groups/adhoc/scripts/run {device_ids:勾选设备, source, params, wait_s:10, encrypt}`；后端把设备 id 通过 `agent_for_device` 映射到在线 Agent，并发执行同一 `script_id`（`grp-xxxxxxxx`），返回 `{script_id,total,ok,failed,results}`；停止走 `/groups/adhoc/scripts/stop`。非 Agent 设备（如 WDA iPhone）不会报错中断，计入 `failed` 并带 `error: 非在线 Agent 设备`。
- Android Agent 新增 `DeviceBridge.kt`（M18 中控桥接）：
  - `clipboard.set {text}` / `clipboard.get {}` → `{ok:true}` / `{ok:true,text}`（真机写入 `phonectl-clip-测试-123` 后读回一致；JS `setClipboard/getClipboard`）
  - `app.openUrl {url}` → 启动 `Intent.ACTION_VIEW`（真机打开 `https://example.com/` 后 `topResumedActivity=com.sec.android.app.sbrowser/.SBrowserMainActivity`；JS `openUrl`）
  - `gallery.push {filename,mime,data_b64}` → 写入 MediaStore `Pictures/phonectl`（≤12MB；真机 96×96 PNG `phonectl-test.png` → `content://media/external/images/media/609`，`size=272`；`content query` 查到行、`/sdcard/Pictures/phonectl/` 文件存在；base64 非法 502 bad_request）；JS `pushGallery(filename,mime,b64)`
- 真机实测（SM S931U / Android 15）：
  - 群控脚本（device_ids=`a1b2c3d4e5f60718`）`console.log('grp-live', params.n); setClipboard('grp-clip-' + params.n); params.n * 2`，n=21 → `grp-bc8475d1 ok=1 failed=0`，result=42，log `grp-live`，随后 `clipboard.get` 得 `grp-clip-21`
  - 群控停止：`while(true){}` wait_s=1.2 → state=running；`/groups/adhoc/scripts/stop` → ok=1；`script.status` → state=stopped duration_ms=1312
  - **Web（headless Chrome 隔离 profile）**：勾选设备卡 `a1b2c3d4e5f60718`，点「群控运行」→ 状态 `grp-b8bd3f83 · ok=1/1 failed=0`，结果行 `• android-a1b2c3d4e5f60718 · finished · 27ms · result=42` / `log: web-grp`
  - 后端单测 `test_group_scripts_run_and_stop_fanout`（2 Agent 扇出、预加载 script_id 只 start、非 Agent 计入 failed、空 device_ids=全部、stop 扇出）；Kotlin JVM 新增 bridge 单测通过；全量 pytest **257 passed**
- 尚未实现（M18 余项）：切组不断流、主分控跨机桥接、远程激活（设备别名/分组持久化、通用文件推送/拉取已在下文落地）。

## 设备别名 / 持久化分组

- 存储：`phonectl/device_groups.py` → `data_root/groups.json`（`aliases` / `groups` / `updated_at`），线程锁写；分组名白名单 `[A-Za-z0-9_\-\u4e00-\u9fff]{1,32}`，别名 ≤40 字符；读取时过滤非法项。
- `GET /devices` 合并 `alias` 字段；Web 设备卡标题显示「别名（否则原名）」，双击标题弹 prompt 设置/清除别名，`hint` 显示结果。
- Web 顶栏新增分组下拉与「保存分组」：勾选设备 → 保存（`PUT /groups/{name}`）→ 下拉选择分组即自动勾选成员（离线设备保留在集合但在 hint 提示 `N 台离线`），勾选集合继续驱动同步模式与群控脚本面板。
- 分组复用：`POST /groups/{name}/actions`、`/groups/{name}/run`、`/groups/{name}/scripts/run`、`/groups/{name}/scripts/stop` 在 `device_ids` 为空时读取保存的分组成员（不再要求显式传 device_ids）；`actions/run` 找不到分组返回 400。
- 真机/浏览器实测（SM S931U / Android 15，headless Chrome 隔离 profile）：
  - `PUT /devices/a1b2c3d4e5f60718/alias {"alias":"测试安卓机"}` → `/devices` 带 `alias`；`PUT /groups/安卓组 {device_ids:[a1b2…]}` → `GET /groups` 含 `安卓组`
  - 保存分组直接跑脚本：`POST /groups/安卓组/scripts/run {source:"console.log('saved-group'); params.x*2",params:{x:21}}`（body 不带 device_ids）→ `grp-3f719b35 ok=1`，result=42，log `saved-group`
  - Web 加载：设备卡标题 `测试安卓机`、title `samsung SM-S931U · a1b2c3d4e5f60718（双击编辑别名）`；分组下拉 `['', '安卓组']`；选择分组后勾选 `card-a1b2c3d4e5f60718`，hint `分组「安卓组」已勾选 1 台`；点「群控运行」→ `grp-1e15c2e6 · ok=1/1 failed=0` / `finished · 29ms · result=42` / `log: web-saved-grp`
  - UI prompt 覆盖：双击别名编辑 → `别名UI`；保存分组 `组UI` → `savedGroups=['安卓组','组UI']`，hint `分组「组UI」已保存（1 台）`
  - 单测 `tests/test_device_groups.py`（存储/非法名/API CRUD/保存分组驱动 group action）；全量 pytest **259 passed**
- 说明：分组只存设备 id 列表，不校验设备仍在线；离线成员在 `/groups` 里保留但执行时由广播/Agent 解析逻辑跳过或计入 failed。

## 通用文件传输（Android Agent）

- `DeviceBridge.kt` 新增 `file.list / file.push / file.pull / file.delete`，根目录为 App 专属外置目录 `getExternalFilesDir(null)/phonectl`（真机 `/storage/emulated/0/Android/data/io.phonectl.agent/files/phonectl`，无需存储权限）；JS 全局 `filePush/filePull/fileList/fileDelete`。
- 安全/限制：相对路径；拒绝 `.`/`..`/canonical 越界；单文件 ≤16MB；`file.delete` 删目录需 `recursive=true`，禁止删根目录；`file.list` 条目含 `name/path/is_dir/size/mtime_ms`，目录优先排序。
- 真机实测（SM S931U / Android 15）：
  - `file.list ""` → `{base: /storage/emulated/0/Android/data/io.phonectl.agent/files/phonectl, entries: []}`
  - `file.push docs/hello.txt`（26 字节 UTF-8 含中文）→ `{path:"docs/hello.txt", size:26}`；`file.pull` 返回一致 base64 `aGVsbG8gcGhvbmVjdGwgZmlsZSDkvaDlpb0=`；`file.list docs` → `[('hello.txt', false, 26)]`
  - 越界 `../secret.txt` → 502 `路径不允许包含 . 或 ..`；缺失文件 → 502 `文件不存在`；删非空目录不带 recursive → 502；`recursive:true` → deleted true，list 归空
  - JS：`console.log(fileList('').length); filePush('js/a.bin','QUJD'); console.log(filePull('js/a.bin')); console.log(fileList('js')[0].name); fileDelete('js/a.bin'); fileList('js').length;` → finished result=0，logs `['0','QUJD','a.bin']`
  - `adb shell ls -la <base>` 可见 `js/` 目录（文件操作落在真实文件系统）
  - Kotlin JVM 新增 `fileHelpersBridgeToHost`；全量 pytest 259 passed（无 Python 改动）

## Web 设备文件管理

- 设备墙侧栏新增「设备文件（Agent）」：Agent 下拉（与 `/agents` 同步）、路径输入 + 浏览/上级、文件选择（multiple）+ 上传 +「图片传相册」勾选、状态行（base+当前路径+条目数）、文件列表（📁 目录点击进入，📄 文件带 下载/删除）、操作日志 `<pre>`。
- 行为：`file.list` 浏览；上传文本/二进制走 `file.push`（到当前目录），勾选「图片传相册」且 MIME `image/*` 时走 `gallery.push`；下载走 `file.pull` 并转 Blob 触发浏览器保存；删除走 `file.delete`（目录 `recursive:true`，带 confirm）；上级拼接去掉最后一段。
- 修复点：早期 `setTimeout(800ms, browseFiles(''))` 会在页面刚加载后覆盖用户主动浏览的目录 → 改为 `loadAgents` 填充 Agent 下拉后按需初始化，且定时兜底仅在 `fileStatus` 为空时执行。
- 浏览器实测（headless Chrome 隔离 profile，SM S931U 真机 Agent）：
  - 浏览 `ui-upload` → `…/files/phonectl/ui-upload · 1 项`，条目 `['📁 sub']`；点击 `sub` → 路径 `ui-upload/sub` 条目 `['📄 a.txt']`；上级 → `ui-upload`
  - DataTransfer 注入 `ui.txt`（16 字节）点上传 → 日志 `⬆ ui-upload/ui.txt (16B)`，状态 `2 项`，条目 `['📁 sub', '📄 ui.txt']`；设备 `file.list ui-upload` 证实
  - 根目录上传 `test.txt`（19 字节）→ 状态 2 项；点「下载」→ 日志 `⬇ test.txt (19B) 已下载`；点「删除」→ 日志 `🗑 test.txt deleted=true`，条目恢复；随后 `file.pull test.txt` 返回 `文件不存在`
  - 勾选「图片传相册」上传 48×48 PNG `ui-pic.png` → 日志 `🖼 相册 ui-pic.png → content://media/external/images/media/610 (159B)`；`content query` 查到 `ui-pic.png` 行；测试产物已清理

## 定时任务 Web 面板 + API

- API（均需 `X-PhoneCtl-Token`）：
  - `GET /schedules` → `{schedules:[...]}`（`kind` = `flow|ai`、`cron|interval`、`payload`、`last_run_at/last_run_id/last_ok/last_error`）
  - `POST /schedules`：`{name, kind?, flow?, flows?, device_id?, variables?, cron?, interval?, goal?, template?, devices?, dry_run?, max_steps?, max_tokens?, max_devices?}`；任务名白名单 `[A-Za-z0-9_-中文]{1,64}`；校验复用 `SchedulerService.add/add_ai`（cron/interval 二选一、flow 必填、AI 需 goal 或已知 template、cron 合法性），失败 400；同名 upsert
  - `DELETE /schedules/{name}` → 404 `schedule_not_found` 或 `{ok:true,name}`
  - `POST /schedules/{name}/run` → 立即执行（`fire_schedule`：flow 走 `state.run_sync`，ai 走 `run_agent` 并传服务当前 `llm`；`ai_state=state` 可看到 Agent 设备）；成功/失败均写回 `last_run_id/last_ok/last_error`；执行异常返回 400 并记录 `last_error`
- Web 设备墙侧栏新增「定时任务」：名称、类型（AI/流程）、流程名、AI 目标/模板、cron 或间隔秒、AI dry-run 勾选；列表显示触发方式与上次结果，支持「立即执行」/「删除」
- 定时触发仍由独立 `phonectl schedule start` 进程消费同一 `schedules.db` 执行（当前 `phonectl serve` 不内嵌 APScheduler，避免测试/多进程重复触发）；「立即执行」则在当前服务内同步运行
- 验证：`tests/test_schedules_api.py` 3 passed（CRUD/鉴权/8 种 400 校验/同名 upsert/删除 404；坏流程 run 写入失败记录；假 LLM AI dry-run 立即执行写回 run_id/last_ok=1）；`tests/test_web.py` 通过；`web/index.html` 内联脚本 `node --check` 通过

## 设备墙 UI v2（多文件 ES Modules）

**结构**：`web/index.html` 只留 shell（232 行）；样式拆 `web/css/{tokens,base,layout,devices,dock,inspector}.css`；逻辑拆 `web/js/*.js` 16 个原生 ES Modules（`api/store/icons/actions/devices/device-panel/inspector/flows/runs/scripts/files/schedules/chat/dock/shortcuts/main`，合计约 1,940 行）；**零构建、零外网依赖**（`tests/test_web.py::test_web_no_external_links` 守门），静态资源走 `GET /web/{path}`（`phonectl/server/app.py`），`index.html` 每次请求重读、改完刷新浏览器即生效。

**布局**：顶栏单行（连接状态 pill `#connState` / `#hint` / 搜索 `#devSearch` / 分组 / 同步模式 / 录制 / 全选 / 刷新 / “⋯” 菜单收纳 token 输入·连接、显示离线、UI 设计器、Agent 会话、快捷键、浅色主题）；右侧 **7 tab dock**（流程 / 运行 / AI 对话 / 脚本 / 文件 / 定时 / 检查器），tab 持久化 `phonectl_dock_tab`、可折叠 `phonectl_dock_collapsed`；**左边缘 `#dockResizer` 可拖动改宽**（`--dock-w`，260–720px clamp、localStorage `phonectl_dock_w`、双击复位，≤1100px 布局隐藏）；浅色主题 `:root[data-theme=light]`；断点 1100px / 720px。

**设备卡**（定宽 220–260px，`.grid` 用 `repeat(auto-fill, minmax(220px, 260px))` + `justify-content:start`，不再 1fr 拉满）：平台图标 + 别名（单击开详情抽屉、双击改名）+ 状态 pill（`data-state` 配色）+ 驱动 pill（WDA / ADB / Agent / CoreDevice / HID）+ “⋯”菜单（改名 / 检查器 / 全屏 / 修复 / 复制 ID）；画面区首帧前显示 loading 脉冲（`img.onload` 或 4s 兜底收起——headless Chrome 对 multipart 不触发 `onload`，旧版同样 `naturalWidth=0`，属环境限制）、锁屏/离线/需修复遮罩保留最后帧 + “我已解锁，重试”、右上角流指标 `15fps · 7KB`（`/debug/pumps`，3s 随设备轮询刷新）；底部操作条 Home / Back / 输入 / 截图 / 全屏。

**设备详情抽屉**（`web/js/device-panel.js`）：右侧 460px 滑出，全屏镜像（复用 `/devices/{id}/stream`）+ Home/Back（`POST /devices/{id}/press`）+ 输入框（`POST /devices/{id}/type {text, submit}`）+ 截图下载（`/screenshot` → Blob）+ 「检查器」跳转；Esc 关闭，关闭时清 `img.src` 断开流订阅。

**元素检查器**（`web/js/inspector.js`）：`GET /devices/{id}/observe` 节点树（type / label / value）+ 右侧 `/screenshot` 上叠加归一化 bbox（`rect / (width,height)`），点树或点图（命中最小子节点）联动高亮；生成 `tap <文字>` / `tapxy <cx> <cy>` 两种步骤，写入当前流程编辑器（`window.phonectlAppendStep`）或存草稿 `localStorage['phonectl_draft_steps']`（可清空/填入编辑器）；底部显示 `screen_text`（OCR 文本）。

**运行时间线**（`web/js/runs.js`）：`POST /flows/{name}/run` 后 `EventSource('/runs/{id}/events?token=')`——**后端 SSE 的 event 名就是事件类型**（start/step/done/error），需对每个类型 `addEventListener`，`onmessage` 收不到；失败回退 700ms 轮询 `/runs/{id}`；结束给 `report.md` 链接。

**收尾补齐（2026-12-25）**：抽屉「全屏」= `#drawer.full` 100vw + 镜像 `max-height: calc(100vh - 200px)`，抽屉头也有全屏切换按钮（`aria-pressed`），Esc 关闭重置；按键栏补禁用占位「切应用 / 旋转 / 音量− / 音量+」（tooltip 写明 `press` 白名单仅 home/back）；卡片勾选框 hover/选中才显示（`@media (hover: none)` 常显），**Shift 连选**（`rangeSelectTo`，按当前可见顺序区间勾选/取消）；日志 `<pre>`（`*Log` / `*Props`）带「复制」按钮（`addLogCopyButtons`）；`tools/web-e2e.py` 新增 `--fullscreen`（断言 full 宽=window.innerWidth + Esc 关闭）、`--light-theme`（切浅色并统计日志复制按钮）、`--inspector-step`（点「加入流程：tapxy」断言草稿步骤）。

**其它**：toast（401 → 提示 token、`device_busy` → 提示会话被占用）；快捷键 `/`搜索 `s`同步 `r`刷新 `j/k`选设备 `Enter`开抽屉 `Esc`关闭 `?`帮助；页面隐藏时暂停 `/devices`（3s）与 `/agents`（8s）轮询，回前台立即补一次；设备搜索按 id/name/alias/platform/state 过滤。

**iOS 底部上划（回主屏 / 多任务）**：XCUITest 合成拖拽的起手点必须落在屏幕最底部约 8pt 边缘带里才会被系统当作手势——真机实测（iPhone 16 Pro / iOS 27.3，文件 App 里上划）：起点 y=865/874 完全无反应；y=870/874 必触发（短拖到 0.41 → App 切换器，长拖到 0.10 → 回主屏）。所以 `WdaDriver.swipe` 加了 `snap_bottom_edge_swipe()`：`y1 >= 0.96h` 且向上位移 `>= 0.10h` 且水平漂移 `<= 60%` 竖直位移时，把起点 y 吸附到 `h-3` 再发 `screen_action drag`（`tests/test_wda_tools.py::test_snap_bottom_edge_swipe_for_ios_home_gesture`；`PHONECTL_SWIPE_DEBUG=1` 时把每次 swipe 的归一化坐标/duration/screen_action 结果/`edge_snap` 写 `$DATA_ROOT/swipe-debug.json` 便于排查）。中屏/斜向/小幅拖动不吸附（仍当普通滑动/滚动）。

**新后端接口**：`POST /devices/{id}/press {button: "home"|"back"}`（`PressIn` 白名单 422；`AppState.press` → `driver.press`；录制中 `back` 记 flow 步骤 `{"op":"back"}`，flow schema 无 home op）。`tests/test_server.py::test_press_button_home_back`。

**测试与验证**：
- `tests/test_web.py` 6 passed：旧契约断言改为读 `_all_web()`（index + js/*.js + css/*.css）；新增 v2 结构（16 个模块文件、7 tab↔panel 一一对应、容器 id、`/press`、草稿、`EventSource(`/runs/`、无内联 onclick）、无外链、`node --check` 全部 JS。
- `tools/web-e2e.py`（headless Chrome + CDP，隔离 profile，随机端口，用完即杀；不要用 `--screenshot`/`--virtual-time-budget` 等 MJPEG 流，会挂到超时）：`--expect-cards 1 --click-tab inspector --open-drawer --inspector --help-overlay --no-console-errors --out ...` 实测 `cards=1`、`pills: 就绪/WDA`、`metrics: 15fps · 7KB`、`loading_hidden:[true]`、`inspector_nodes=85`（`已读取 00008140-000 · 85 个节点 · 402×874`）、`tab_active=true`、`drawer_open=true`、`help_open=true`、`console_errors=[]`、无横向溢出。
- 真机：`POST /devices/00008030-…/press {"button":"back"}` → `{"ok":true,"button":"back"}`，`volume_up` → 422。
- 全量：`env -u DEEPSEEK_API_KEY … .venv/bin/python -m pytest -q` → **629 passed, 36 skipped**。
- 真机 E2E 追加（`tools/web-e2e.py`）：`--run-flow ui-smoke-observe`（临时流程 `[observe, sleep 1, observe]`，跑完已从 `profiles/flows.json` 移除）→ 运行面板按 SSE `/runs/{id}/events` 实时出 3 步 ✔、pill「完成」、`report.md · run 20261225-141433-ui-smoke-observe-12fac1`；`--drawer-type hello-ui` → 抽屉输入框点发送，命中设置 App 已聚焦的搜索框：toast「已发送输入」，手机 `observe` 文本出现「未找到"hello-ui"的相关结果」；无聚焦输入框时 toast 显示 503 `no_focused_field`（错误路径也验了）。
- 卡片流懒加载（2026-12-25）：`devices.js` 用 `IntersectionObserver`（`rootMargin: '300px 0px'`，阈值 0.01）观察每张 `.card`：进入视口（含 300px 预加载带）才 `startStream`，离开视口 `stopStream`（清 timer、`removeAttribute('src')` 断开 MJPEG 订阅、loading 文案「已暂停（滚回可视区自动恢复）」；`img.onerror` 在 `data-streamUrl` 为空时直接忽略，避免把暂停当断流重连）；设备被过滤掉时 `cleanupCard` 同时 unobserve + 停流；不支持 IntersectionObserver 的浏览器退回立即开流。E2E `--lazy`：插 `flex:0 0 3000px` 占位把卡片挤出视口 → `streamUrl` 清空（`lazy_paused_stream_active=false`），移除占位 → 自动恢复（`lazy_resumed_stream_active=true`），visible 状态仍 `15fps`。
- 未验：有头 Chrome 下的真实画面观感（headless 曾经不解码 multipart 流；后来 light 主题截图已能看到 MJPEG 帧）。
