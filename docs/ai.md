# AI 驱动：自然语言 → 工具循环 → 证据

## 入口

| 入口 | 用法 |
|---|---|
| CLI | `phonectl ask "打开设置进入无线局域网再返回"`（`--max-steps 12`，`--device <id>` 可选） |
| HTTP SSE | `POST /api/chat` `{goal, device_id?, max_steps?}` → SSE 事件 `assistant / tool / answer / ask_human / error / done` |
| Web | 设备墙右侧「AI 对话」输入一句话目标 → 「发送」，逐行显示每步工具调用与结果 |
| 流程生成 | `phonectl flow-gen "..." --save`（生成静态流程 JSON，不操作设备，走 `chat_json`） |

## 配置（OpenAI 兼容，密钥只走环境变量）

- 显式：`PHONECTL_LLM_BASE_URL`、`PHONECTL_LLM_API_KEY`、`PHONECTL_LLM_MODEL`（`PHONECTL_LLM_TIMEOUT` 默认 60s）
- 回落 DeepSeek：有 `DEEPSEEK_API_KEY` 时自动用 `DEEPSEEK_BASE_URL`（默认 `https://api.deepseek.com`）+ `deepseek-chat`
- 本地起服务示例（不落库）：
  `eval "$(grep -E '^DEEPSEEK_(API_KEY|BASE_URL)=' .env | sed 's/^/export /')" && PHONECTL_TOKEN=... phonectl serve`

## Agent 循环（`phonectl/ai/agent.py`）

- 工具（OpenAI function calling）：`observe` / `find` / `tap_text` / `tap_xy` / `swipe` / `type_text` / `wait_text` / `press(home|back)` / `ask_human`
- 系统提示强制：先 observe；优先按文字点按（`tap_text` 内部走感知链 tree→OCR→模板，定位失败**不点**并返回 error）；一次一个工具；无法继续用 `ask_human`；完成直接给中文总结不再调工具
- 安全：未知工具名 → 作为 `{"error":"unknown_tool"}` 回喂模型不执行；单工具异常同理回喂；`max_steps` 封顶；`ask_human` 立即停
- 证据：独立目录 `runs/ai-<时间>-<4位>/`，`report.md` + `run.json`（每步 `op=ai:<工具>`、detail、定位 bbox），失败步骤自动附截图；`answer` 记为 `final` 步

## 测试

`tests/test_agent.py`：tap_text 成功回填/证据落盘、定位失败不点且 FAIL+截图、ask_human 停止、max_steps、未知工具回喂、tap_xy/type/swipe/press/find/wait_text、LlmConfig DeepSeek 回落与优先级；
`tests/test_server.py::test_api_chat_sse`：SSE 事件顺序与 422/404；`tests/test_web.py`：前端断言。

## 多设备 AI 群控

- 选择器（`phonectl/ai/selectors.py`）：`devices` 支持 `{mode:'all'}` / `{mode:'group',name:'分组名'}`（读 `data_root/groups.json`）/ `{mode:'ids',device_ids:[...]}` / `{mode:'single',device_id:'...'}`，也支持字符串 `all` / `group:名` / `id1,id2`；省略=当前目标集合；校验设备必须存在、去重保序、超过 `max_devices`（默认 8，最大 32）报错。
- 多设备工具（`phonectl/ai/multi.py`，已并入 `TOOL_SCHEMAS`）：
  - `list_devices` → 设备 id/平台/名称/别名/状态/selected + aliases/groups
  - `observe_many {devices?}` → 并发读取多台 screen_text / nodes_count / viewport，逐台 error 隔离
  - `tap_text_many {target, by?, devices?}` → 每台按文字定位点按；定位失败不盲点并逐台返回 error；`dry_run` 只定位返回 planned/bbox
  - `broadcast_action {action: tap|swipe|type|press, ..., devices?}` → 复用 `state.broadcast_action`（tap/swipe/type）或并发 `press`；`dry_run` 返回 planned 不执行
- `dry_run`（`run_agent(..., dry_run=True)` / `POST /api/chat {dry_run:true}` / CLI `phonectl ask --dry-run`）：所有写操作（tap_xy/swipe/type_text/press/tap_text/tap_text_many/broadcast_action）只规划不执行；observe/find/list_devices 仍只读执行；prompt 明确告知模型处于规划模式。
- 提示模板：`PROMPT_TEMPLATES = observe_all / home_all / open_settings_all`；HTTP `POST /api/chat {template:'observe_all', devices:'all', dry_run:true}`（goal 可空）；CLI `phonectl ask --template home_all --all --dry-run`；`goal` 为空且无 template 仍 422。
- 证据：run.json / report.md meta 增加 `devices` 与 `dry_run`，report 头部打印「设备集合」「模式: dry-run」；多设备运行结束为每台设备保存 `final-<id>.png` 截图证据（`ai:evidence` 条目）。
- 实测（DeepSeek `deepseek-chat` 真实 function calling，2026-12-22）：
  - dry-run（devices=ids [R5CX00FAKE01, a1b2c3d4e5f60718]）：模型 4 步 `assistant → list_devices → observe_many {devices:{mode:'all'}} → broadcast_action {action:'press',key:'home',devices:{mode:'ids',...}} → answer`；broadcast 返回 `ok:true dry_run:true total:2`，两台均未真实按键，answer 汇报当前界面并说明 dry-run；done `{ok:true, dry_run:true, devices:[...]}`
  - 非 dry-run（同 2 台目标，goal 要求广播 home）：模型调用 `broadcast_action {action:'press',key:'home',devices:{mode:'all'}}` → 3 台设备（含 iPhone）`ok=3 failed=0`；`adb` 检查 Android 前台变为 `com.sec.android.app.launcher/.activities.LauncherActivity`（真实回到桌面）；run `ai-20261222-164254-f2f4` report 含设备集合与 2 张 final 截图
  - 单测 `tests/test_agent_multi.py` 6 个：选择器（all/group/ids/single/上限/未知）、多工具（list/observe/tap_text_many 定位失败不盲点/broadcast tap/swipe/type/press/dry-run/选择器覆盖目标）、单工具 dry-run 不落盘、run_agent 多机 dry-run + 真实 fanout + 证据截图、/api/chat 校验；全量 275 passed, 1 skipped
- 尚未实现（M21 余项，2026-12-23 核对）：prompt 精修面板、workflow 生成混合步骤与可视化编辑、危险动作二次确认、证据回放 UI、步数/设备数硬限（token 预算、MCP stdio 客户端与官方 Everything server 实测、定时 AI 任务、Web 定时任务面板均已在后续小节落地）。

## Token 预算 / Web 多设备 AI 面板 / MCP 客户端

- **token 预算**：`LlmClient.chat_completion` 把响应 `usage` 附在消息 `_usage`（不回传 API）；`run_agent(..., max_tokens=N)` 累计 `total_tokens`（无 usage 时按消息+响应字符数/4 估算）；当响应带工具调用且 `tokens_used > max_tokens` 时**不执行该步工具**，reason `token_budget_exceeded`、证据记录 `budget_exhausted` FAIL；最终回复（无工具调用）即使超预算也接受返回。HTTP `POST /api/chat {max_tokens}`、CLI `phonectl ask --max-tokens`；done/result 带 `tokens_used`；Web 输入框 `chatMaxTokens`。
- **Web AI 面板增强**：新增提示模板下拉（自定义/观察全部/全部回桌面/全部打开设置）、范围选择（当前设备/勾选设备/全部设备）、dry-run 勾选、token 预算输入；done 行显示 `设备=... · dry-run · tokens=N`。
  - headless Chrome 实测（模板 observe_all + 范围勾选设备 `a1b2c3d4e5f60718` + dry-run，goal 为空可发）：真实 DeepSeek 调用 `list_devices → observe_many → answer`，chatLog 显示三台设备当前主屏幕摘要，done `完成 · runs/ai-20261222-164703-8944/report.md · 设备=a1b2c3d4e5f60718 · dry-run · tokens=7621`
- **MCP stdio 客户端（`phonectl/mcp_client.py`）**：`McpStdioClient` 支持 newline 与 Content-Length(LSP) 两种帧、initialize / notifications/initialized / tools/list / tools/call、超时与 stderr 尾部诊断、上下文管理清理子进程；CLI `phonectl mcp-call --cmd "..." --list | --tool name --args '{...}' [--framing newline|lsp] [--timeout]`。
  - 单测 `tests/test_mcp_client.py`：内置 fake stdio MCP server（echo/add/sleep/boom），验证 initialize/list/call/错误码/超时/清理/CLI（3 passed）
  - **真实第三方 MCP server 实测**：`npx -y @modelcontextprotocol/server-everything`（官方 Everything Reference Server 2.0.0）→ `--list` 列出 echo/get-sum/... 工具；`--tool echo {"message":"hello-from-phone-ctl"}` → `Echo: hello-from-phone-ctl`；`--tool get-sum {"a":19,"b":23}` → `The sum of 19 and 23 is 42.`
- 测试：`tests/test_agent_multi.py` 新增 token 预算/无 usage 估算 2 个；全量 pytest **280 passed, 1 skipped**
- 剩余（M21）：定时 AI 任务（scheduler 仅支持 flow）、prompt 精修/可视化编辑、MCP 工具注入 AI 工具循环（当前 MCP client 为独立 CLI）

## 定时 AI 任务

- scheduler 扩展：`schedules` 表新增 `kind`（'flow'|'ai'）与 `payload` JSON 列，旧库自动 `ALTER TABLE` 迁移；`SchedulerService.add_ai(name, goal="", template=?, devices=?, dry_run=?, max_steps=?, max_tokens=?, max_devices=?, cron|interval)` 校验 goal/template 必填（template 必须存在）、cron/interval 二选一。
- 触发分发 `phonectl/scheduler/ai_task.py::fire_schedule(cfg, rec)`：flow 记录走原 `run_sync`；ai 记录调 `run_agent`（设备选择器解析、dry-run、max_steps、max_tokens），返回 `{run_id, ok, error}` 供 scheduler 写 `last_run_id/last_ok/last_error`；证据 report 带设备集合/dry-run/最终截图。
- CLI：`phonectl schedule add <name> --cron "0 9 * * *" | --interval N --ai --goal "..." | --template observe_all --devices all|group:名|id1,id2 --dry-run --max-steps --max-tokens --max-devices`；`schedule list` 显示 `ai:<template或goal> [dry-run]`；`schedule remove` 不变；`schedule-start` 用同一 `fire_schedule`。
- 修复：`cmd_ask` 与 `fire_ai` 创建 AppState 后补 `refresh_devices()`（否则 CLI/调度进程里 `device_id()` 报「没有已连接设备」）；`SchedulerService.shutdown` 改为 `wait=True` 再 `store.close()`，避免运行中的任务写已关闭 DB 抛 `ProgrammingError`。
- 实测（2026-12-22）：
  - 单测 `tests/test_scheduler_ai.py` 4 个：旧库迁移、add_ai 校验、fake LLM dry-run 触发落库（report 含 dry-run/设备集合/答案，无点击）、CLI add/list/remove
  - 真实调度：临时 data_root + `add_ai("real-ai-dry", template=observe_all, devices={mode:'ids',device_ids:['R5CX00FAKE01']}, dry_run=True, max_steps=4, interval=3)` 启动后自动触发 → `last_run_id=ai-20261222-165049-5efc, last_ok=1`，report.md 头部 `设备集合: R5CX00FAKE01` / `模式: dry-run（只规划，未真实点击/输入/按键）`，结果 ✅ 通过（真实 DeepSeek，约 6s）
  - 注意：独立 `phonectl schedule start` 进程只有默认 ADB/WDA 驱动，设备选择器只能选 ADB/WDA 设备 id（如 `R5CX00FAKE01`、iPhone UDID）；Agent 设备（如 `a1b2c3d4e5f60718`）只存在于 `phonectl serve` 进程内的 AgentRegistry，用 CLI 调度时选它会报「未知/离线」。
- 全量 pytest **284 passed, 1 skipped**（需在干净 env 下跑，避免 shell 中已 export 的 DEEPSEEK_* 影响 `test_llm_config_requires_env`）。
- 剩余：prompt 精修/可视化编辑未做（Web 定时任务管理面板已实现，见 `web/index.html` 定时任务区）。

## observe 补全与提交键输入

- **observe 信息补全**：`phonectl/ai/agent.py::_observe_result` 返回节点 `type/label/name/value/center`（归一化点击坐标）；过滤滚动条与单字符键盘键；截断上限 60 并返回 `nodes_truncated`；`screen_text` 保留 1500 字。`WdaDriver.observe` 的 `screen_text` 对 `TextField` 输出 `label[value]`（如 `收件人：[13800138000]`）。
- **提交/确认输入**：`type_text` 工具和 `POST /devices/{id}/type` 支持 `submit: true`；`WdaDriver.type_text` 透传 iPhone Use 的 `submit=True`（内部 `/wda/keys ["\n"]`）；`CompositeDriver`/`AppState` 对不支持的驱动返回明确错误。
- **Agent 防循环**：工具消息预算 8000 字（保留完整 observe JSON）；连续 2/3 步相同工具调用+结果且包含非 observe 动作时停止并记录 `stuck_repeating`。
- **系统提示**：新增 observe 字段说明、iOS 短信流程（收件人 submit=true 确认 → `name=messageBodyField` center 点击 → 输入正文 → 确认目标后点「发送」）、重复调用即 `ask_human`。
- **真机安全验证（设备 A iPhone 16 Pro，未发送）**：新信息界面输入 `13800138000` + `submit=true` → 收件人变成绿色 chip；点 `messageBodyField` center (0.5236,0.5818) 输入 `Hello world` → 「发送」按钮（name=sendButton）出现；整个过程未点击发送；截图证据已留存。
- 测试：`tests/test_agent.py`（observe 字段/长节点、submit 透传、循环检测）、`tests/test_wda_observe_submit.py`（WDA value/submit 映射）、`tests/test_server.py` 提交参数。

## Home 前台确认 + launch_app 工具

- **Home 竞态修复**：`WdaDriver.press("home")` 向 iPhone Use 传 `verify=True`（等待 SpringBoard 到前台），避免 Home 返回后立即 observe 拿到旧 App 树。
- **新增 `launch_app(bundle_id)` Agent 工具**：直接经 WDA 启动 App（地图 `com.apple.Maps` 等），系统提示要求优先 launch_app 而不是点桌面图标/猜坐标，避免桌面小组件叠放文本（含隐藏 App 名）误导坐标。
- 测试：`test_wda_press_home_verifies_foreground`、`test_agent_launch_app_tool`；修复后真实 `POST /api/chat {"goal":"打开地图"}` 3 步成功（run `ai-20261224-165831-4c25`，answer「已打开「地图」App…」，ok:true）。
