# Agent 会话页（DeepSeek Harness Web + phone-ctl MCP）

独立会话页面：浏览器打开就能用中文和 Agent 对话，通过 phone-ctl 的 MCP 工具观察/操作已连接的 iPhone/Android。
实现方式：复用开源 **DeepSeek Harness Web**（MIT，`@deepseek-ai/dsh@0.4.0-alpha.1`），用一份 patch 把它裁剪成
「手机控制模式」；不重写对话 UI，代码只保留 phone-ctl 自己的 MCP 工具、skill 与启动器。

## 前置

| 依赖 | 说明 |
|---|---|
| Node `^24.22.3` 或 `>=26.13.1` | dsh 要求；`scripts/agent-web.sh` 在当前 node 太旧时会尝试 `nvm use 24.22.3` |
| `PHONECTL_TOKEN` | 与 `phonectl serve` / `phonectl mcp` 一致的令牌（`phonectl mcp` 现在会校验它；为空则不鉴权） |
| `phonectl mcp`（默认 8841） | 提供 19 个设备工具：`devices_list`/`list_devices`/`observe`/`observe_many`/`find`/`tap_text`/`tap_text_many`/`broadcast_action`/`tap_xy`/`swipe`/`type_text`/`wait_text`/`run_flow`/`run_status`/`flows_list`/`screenshot`/`record_start`/`record_stop`/`runs_diff` |
| `DEEPSEEK_API_KEY` | 模型调用（默认 DeepSeek 官方 `deepseek-official` / `deepseek-flash`）。**不要**把 `DEEPSEEK_BASE_URL` 设成根地址，DSH 走 Messages 协议默认 `https://api.deepseek.com/anthropic` |

## 启动

```bash
# 终端 1：设备 MCP 服务
cd ~/phone-ctl
PHONECTL_TOKEN=your-token .venv/bin/python -m phonectl mcp

# 终端 2：Agent 会话页（首次会通过 npx 拉取 dsh）
export PHONECTL_TOKEN=your-token
export DEEPSEEK_API_KEY=...        # 或从既有 .env 读取
./scripts/agent-web.sh             # 默认端口 8830
# 日志会打印带一次性 token 的入口 URL：http://127.0.0.1:8830/?token=...
```

打开日志里的 URL 即可（token 每次重启变化）。之后会话页里新会话默认就是 `phone-ctl` 模式，直接说：
「看看现在屏幕上是什么」「打开设置进入关于手机」「在全部设备上回到桌面」。

## 启动器做了什么（`scripts/agent-web.sh`）

- 数据目录：`$PHONECTL_DATA/chat/`（默认 `~/Library/Application Support/phone-ctl/chat/`）
  - `dsh-home/`：DSH_HOME（会话 JSONL、设置、凭据引用，`chmod 700` 父目录）
  - `workspace-root/`：固定 workspace 根（DSH 首次会在其下建 `deepseek-harness/default-workspace`，不写用户 `~/Documents`）
  - `phone-ctl.patch.yml`：由 `profiles/agent-web/phone-ctl.patch.yml.tpl` 渲染（0600，含 token，不外传）
- 环境变量：`PHONECTL_TOKEN`、`PHONECTL_MCP_URL`、`PHONECTL_AGENT_PORT`(8830)、`PHONECTL_DATA`、
  `PHONECTL_DSH_HOME`、`PHONECTL_AGENT_WORKSPACE_ROOT`、`PHONECTL_AGENT_SKILLS_DIR`(默认 `profiles/skills`)、
  `PHONECTL_DSH_VERSION`(0.4.0-alpha.1)、`PHONECTL_DSH_BIN` / `PHONECTL_DSH_USE_PATH=1`（覆盖 npx）。
- 运行：`npx -y @deepseek-ai/dsh@<version> --profile web --patch <渲染后的 patch> --no-open --port <port>`。
- 启动器会把 dsh 打印的带 token 入口 URL 写入 `$DATA_ROOT/chat/agent-url.txt`（0600），设备墙顶栏「Agent 会话 ↗」
  按钮走 `GET /agent/entry`（需 token）→ 302 跳转到该 URL；dsh 未启动时返回 503 `agent_web_not_running`。

## 裁剪内容（patch 做的事）

| 目标 | 条目（`--dump-config` 中的 id） | 效果 |
|---|---|---|
| 接 MCP | `mcp-manager.config.servers.phone-ctl` | streamable-http + `X-PhoneCtl-Token`，模型工具名 `mcp__phone-ctl__<tool>` |
| 关日志上传 | `session-log-deepseek.enabled=false` | 会话日志只落本地 `dsh-home/sessions/*.jsonl.zstd` |
| 关埋点/遥测 | `session-log-deepseek.enabled=false`、`session-telemetry-otel.mode=DISABLED`、`product-analytics.enabled=false`、`desktop-product-telemetry.disabled=true`、`DSH_TELEMETRY_DISABLED=1`；UI 隐藏会话菜单「反馈」与消息赞踩 | 提交反馈不再触发 OTel 会话日志上传；菜单仅剩本地导出三项 |
| 固定 workspace | `workspace-controller.config.documentsDirectory=<workspace-root>` | 首次工作区建在 `<workspace-root>/deepseek-harness/default-workspace` |
| 只留手机模式 | 禁用 `preset-standard/chat/ptc/minimal/cordis`；`insert` 新 `preset-phone-ctl`；`agent-preset-registry.default=phone-ctl` | 新会话唯一模式 `phone-ctl`，工具白名单只含 19 个 `mcp__phone-ctl__*`（**无 shell/文件/web 工具**） |
| Skill | `skill-filesystem`（`includeDefaultRoots:false` + `customSkillDirs: profiles/skills`） | 只加载 `profiles/skills/phone-ctl-device-control/SKILL.md`（设备控制规程），不扫家目录 |
| 隐编码面板 | 禁用 `ui-sidebar-files/terminal/browser/documentpreview`、`ui-code-viewer`、`ui-deliverables`、`ui-jobs`、`ui-cua`、`ui-open-in-app` | 页面只留会话侧栏/对话/输入框（保留 `ui-workspace` 等服务，否则客户端起不来） |

## 配置大模型（Agent 会话页）

Agent 会话页（DSH Web，默认 8830）自带设置弹层，配置入口：

- 左下角 **「⋯ 更多」**（账号/设置菜单）→ **设置**（Web 快捷键 `⌥⌘,`）→ 左侧 **模型**
  - 「DeepSeek API」点 **编辑**：`API 密钥`（password，留空则用环境变量 `DEEPSEEK_API_KEY`）、`Base URL`（默认 `https://api.deepseek.com/anthropic`，留空用环境 `DEEPSEEK_BASE_URL`）、模型列表（`deepseek-flash` / `deepseek-v4-pro`，可添加模型）、高级设置；
  - **添加模型提供商**：接其它 OpenAI/Anthropic 兼容服务；
  - **辅助模型**：生成会话标题/自动审查用的模型。
- 凭据保存在 `$DSH_HOME/.credentials.yaml`（`~/Library/Application Support/phone-ctl/chat/dsh-home/`，0600）；也可以只靠启动环境里的 `DEEPSEEK_API_KEY`（`scripts/agent-web.sh` 继承当前 shell）。
- 注意：`ui-phone-ctl` fork 插件早期版本把「更多」按钮当冗余入口隐藏了 → 设置弹层没了入口；2026-12-28 已修（`HIDE_CLICKABLE_TEXTS` 不再含 `更多`；菜单里只保留「设置」，`意见反馈` / `登录` / `退出登录` 都隐藏——我们需要的是 API Key 配置，不用 DSH 账号登录），刷新页面后左下角「更多」回来，点开只有「设置」。
- 设备墙的「AI 设置」（`⋯` 菜单 → AI 设置，写 `llm.json`）只作用于设备墙 `/api/chat` 等 phone-ctl 自身的 AI 功能，和 Agent 会话页（DSH）的模型配置是两套。

## 安全边界

- **模型只看得到 phone-ctl MCP 工具**（已实测：新会话问"有哪些工具"只列 19 个 `mcp__phone-ctl__*`）。
- **MCP 层校验**：`phonectl mcp` 设置 `PHONECTL_TOKEN` 后强制 `X-PhoneCtl-Token`/`?token=`，否则 401；
  多设备选择器校验设备存在；写工具支持 `dry_run=true`（只定位/规划，不触碰设备）；定位失败不盲点。
- **模型能直接看图**：`observe(include_image=true)` / `screenshot` 返回 MCP image 块（按魔数声明 png/jpeg，真实设备截图会被模型直接看到；DSH 会校验 mime 与字节一致）。
- **DSH 审批不拦 MCP 工具**（spike 实测 `tap_text` 直接执行）：写操作审批策略必须在 phone-ctl MCP 层实现（待做）。
- **界面打磨**：客户端插件 `@deepseek-ai/dsh-client-ui-phone-ctl`（源码在 `packaging/desktop/agent/plugin/ui-phone-ctl/`，打包时由 `prepare_agent.py` 装配）做手机控制模式的精简界面：
  去掉编码工具向且无用的入口——侧栏「插件/自动化任务」（`更多` 面板列表）等、工作区标题文字、工作区行与添加工作区按钮（保留会话搜索/视图选项与会话列表、**左下角「更多」设置/账号菜单入口**，2026-12-28 修回）、首屏工作区选择、
  输入框权限下拉、右侧「环境」会话面板与右侧 dock、右上会话面板/右侧边栏按钮；隐藏模型名前的数字角标；
  保留：品牌区、新会话、会话列表、对话/轨迹标签、模型切换、更多操作（…）。
  左上角 PhoneCtl logo + “PhoneCtl Agent / 手机控制 · 对话即操作”，首屏标题/图标换 PhoneCtl、模式名“手机控制”、
  输入框占位文案改手机控制；自动关闭预览弹窗；右下角显示「PhoneCtl 手机控制」状态条；浏览器标题 `PhoneCtl Agent · 手机控制`。
  打包版会装配该插件（随包 `Resources/agent/dsh`）；源码态默认使用 stock `npx @deepseek-ai/dsh@0.4.0-alpha.1` 并加载 patch 模板（`profiles/agent-web/phone-ctl.patch.yml.tpl`）；需要完整 fork 源码/build 步骤见 `third_party/dsh/UPSTREAM.md`。
- **待办**：动态设备条（实时设备/分组状态）、截图/证据卡、写操作审批策略（MCP 层）、对话页鉴权与 phone-ctl token 对齐。

## 反向代理 / 对外访问

推荐给会话页单独子域名（cookie `Path=/` 无需改写），由 `deploy/Caddyfile.example` 里的 `agent.example.com` 块反代到 8830：

```bash
PHONECTL_AGENT_PUBLIC_URL=https://agent.example.com/ \
PHONECTL_AGENT_TRUSTED_HOSTS=agent.example.com \
./scripts/agent-web.sh
```

同源前缀 `/agent/` 也可用，但反代需按 DSH `public-deployments` 文档：保留 Host、剥离前缀、转发 Upgrade、并把 DSH 下发的 cookie `Path=/` 改写为 `Path=/agent/`（否则登录后仍 403/跳丢）。

