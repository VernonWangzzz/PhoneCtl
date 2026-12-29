# PhoneCtl 使用指南（总入口）

这份文档按「装好 → 连设备 → 日常使用 → 管理员发布」把整套用法串起来，面向三类读者：

| 你是谁 | 先看 |
|---|---|
| 拿到 dmg 的普通用户 | 第 1、3、4、5 节 + 第 11 节常见问题 |
| 管理员 / 厂商（发新版） | 第 9 节 + 第 10 节 |
| 开发者（源码跑、改代码） | 先看 [`docs/developer.md`](developer.md)（代码地图/架构/扩展点/测试/打包坑），再按第 2、6–8 节与第 13 节索引 |

- 开发者指南：`docs/developer.md`（代码地图、核心数据流、扩展点、开发/调试工作流、冻结态打包坑、测试地图）
- 桌面客户端细节：`docs/desktop.md`
- 设备墙 Web：`docs/web.md`
- 流程语法：`docs/flows.md`
- 源码/接口参考：`README.md`、`docs/developer.md`

---

## 1. 5 分钟上手（桌面客户端）

1. **安装**：拿到 `PhoneCtl-<版本>.dmg`，把 `PhoneCtl.app` 拖到「应用程序」。
2. **首次打开**：右键 `PhoneCtl.app` → **打开**（当前是 ad-hoc 签名、未做 Apple 公证，直接双击会被 Gatekeeper 拦一次）。仍被拦时执行：
   ```bash
   xattr -dr com.apple.quarantine /Applications/PhoneCtl.app
   ```
3. 双击打开后会自动：启动后台边车（控制面 `127.0.0.1:8840`）→ 打开 **PhoneCtl 设备墙窗口**（独立窗口，不跳浏览器）。
4. **连设备**：插上 iPhone / Android（要求见第 4 节），设备墙会自动出现设备卡片；点画面＝真机点按，按住拖动＝滑动。
5. **停止**：关窗口 / ⌘Q 会连同后台边车一起退出；再次双击会重新拉起。

> 数据都在本机：`~/Library/Application Support/phone-ctl/`。控制面只监听 `127.0.0.1:8840`，不对外暴露。

---

## 2. 源码 / 开发者模式上手

环境要求：macOS、Python 3.11+（仓库用 3.13 的 `.venv`）。

```bash
cd ~/phone-ctl
/opt/homebrew/bin/python3.13 -m venv .venv
.venv/bin/pip install -e ".[dev]"

.venv/bin/python -m phonectl setup --non-interactive   # 初始化数据目录与 token（幂等）
.venv/bin/python -m phonectl devices                    # 列已连接设备
.venv/bin/python -m phonectl observe                    # 读屏幕（节点树 + 文本 + 截图）
.venv/bin/python -m phonectl find "Add To Cart"         # 定位元素
.venv/bin/python -m phonectl tap-text "Add To Cart"     # 定位后点按（定位失败不盲点）
```

一键起全部本地服务（幂等）：

```bash
bash scripts/start-all.sh          # 控制面 8840 + MCP 8841 + Agent 会话页 8830
bash scripts/stop-all.sh           # 一键停（--force 按端口兜底）
```

- `scripts/start-all.sh` 会自动从仓库根 `.env` 或 `~/.phone-ctl.env` 补 `DEEPSEEK_API_KEY/DEEPSEEK_BASE_URL`，并打印三条入口 URL。
- 跑测试：`make test`（或 `bash scripts/ci.sh`），单测不需要真机。
- 源码态与桌面客户端共用同一数据目录（`~/Library/Application Support/phone-ctl`，可用 `PHONECTL_DATA` 覆盖）。

---

## 3. 设备墙（Web 界面）日常使用

设备墙就是 PhoneCtl 窗口里的页面（`http://127.0.0.1:8840/?token=…`）。主要区域：

| 区域 | 用途 |
|---|---|
| 顶栏 | 连接状态、设备搜索、录制、同步模式、刷新、右上「⋯」菜单（AI 设置 / 关于）、帮助 |
| 设备宫格 | 每台设备一张卡：实时画面（MJPEG，约 11–16fps）、驱动徽标（WDA / CoreDevice / adb / Agent / CDP）、状态（就绪/运行中/已锁屏/离线/需修复）、`⋯` 菜单（详情、修复引导等） |
| 点按 / 滑动 | 点画面 = 真机点按；按住拖动 = 滑动（位移小当点按）；勾选多台 +「同步模式」= 广播点按/滑动到全部勾选设备 |
| 流程面板 | 列出 `profiles/*.json` 里的流程，点「运行」对当前选中设备执行；可编辑/校验/保存/录制新流程 |
| 脚本 / 设备文件 | Agent 设备可下发 JS 脚本、浏览/上传/下载设备文件 |
| 检查器 | 查看设备当前屏幕的节点/文本/截图，辅助定位 |
| AI 对话 | 用自然语言指挥设备（使用「⋯ → AI 设置」里配置的模型） |
| 环境自检横幅 | 缺依赖/缺资源时在顶部提示；绿勾全过时不显示 |
| WDA 修复引导 | iPhone WDA 连不上时，设备卡上出现「WDA 修复引导」按钮，弹出编号步骤 + 重试/重建/复制命令等按钮 |

- 快捷操作：顶栏「● 录制」→ 操作设备 →「■ 停止录制」保存成流程；流程卡片「编辑」可改 JSON，「校验」再「保存」。
- 菜单 `PhoneCtl → 打开 Agent 会话`（或顶栏「Agent 会话 ↗」）会在 app 内新窗口打开 DSH Agent 会话页（见第 8 节）。
- 菜单 `PhoneCtl → 在浏览器打开` 可用系统浏览器打开同一个设备墙。
- Web 里触发的下载（截图、导出）直接保存到系统「下载」目录。

---

## 4. 连接设备

### 4.1 iPhone（两条路）

**路线 A：WDA（功能最全：节点树、文字输入、MJPEG 流）**

1. 这台 Mac 需要安装完整 **Xcode**（App Store）并登录 Apple ID（WDA 首次编译/签名用）。
2. iPhone 插 USB：解锁、信任此电脑、打开「开发者模式」。
3. 首次在设备墙上跑 iPhone 时，iPhone 上会弹出「不受信任的开发者」提示 → 到 iPhone **设置 → 通用 → VPN 与设备管理** 里信任对应开发者证书（或点设备卡「WDA 修复引导」按提示处理）。
4. 仍不行时用设备卡上的「WDA 修复引导」，或命令行 `phonectl repair --rebuild`（重新签名并启动 WDA）。
5. 常见诊断码：`profile_untrusted`（去手机信任证书）、`wda_starting`（等一会重试）、`device_not_registered`（这台 iPhone 的 UDID 没在 Apple 开发者团队注册，WDA 签名失败 → 走 CoreDevice 路线）。

**路线 B：CoreDevice（免 Xcode，内置 pymobiledevice3，自动兜底）**

- 当 WDA 不可用或设备未注册时，会自动用 CoreDevice 出画面/截图/点按/滑动（设备卡驱动显示 CoreDevice）。
- 不需要本机安装 Xcode（包内已内置 pymobiledevice3）。
- 限制：iOS 26 的 CoreDevice 不支持 HID 文字输入（`type_text` 不可用）；依赖节点树的步骤（如 `tap Text` 的部分定位）不可用，OCR 定位/坐标点按可用。

### 4.2 Android

- 内置 adb，不需要装 Android SDK。
- 手机开启「开发者选项 → USB 调试」，插 USB 后手机上勾选「允许 USB 调试」。
- 设备卡出现后即可投屏（scrcpy 流）/点按/滑动/输入/流程。
- 中文输入可能依赖 ADBKeyboard（部分场景）。

### 4.3 macOS PC 自动化（可选）

- 在系统设置 → 隐私与安全性里给 PhoneCtl 授予「辅助功能」+「屏幕录制」权限。
- 细节与限制见 `docs/pc-driver.md`。

### 4.4 Web 自动化（开发调试，默认隐藏）

- 默认菜单不显示「新建 Web 自动化窗口」。需要时用 `PHONECTL_ELECTRON_WEB_WINDOW=1` 启动 PhoneCtl，菜单 `PhoneCtl → 新建 Web 自动化窗口` 会出现；打开后设备墙里会出现 `web-<id>` 设备（初始 `about:blank`，由流程/脚本用 `launch <url>` 导航）。
- 也可以用外部 Chrome（带 `--remote-debugging-port`）+ `PHONECTL_WEB_CDP_URL` 接入，见 `docs/web-driver.md`。

---

## 5. 流程（Flow）

流程是 JSON 文件，放在 `<数据目录>/profiles/`（仓库源码里是 `profiles/`）。示例：

```json
{
  "ios-settings": {
    "description": "只读巡检",
    "variables": { "bundle": "com.apple.Preferences" },
    "steps": [
      "launch {{bundle}}",
      { "op": "wait", "text": "飞行模式", "timeout": 10 },
      { "op": "tap", "text": "无线局域网" },
      { "op": "observe" }
    ]
  }
}
```

常用步骤：`launch <bundle/url>`、`tap <文案>`、`tapc <文案>`、`tapxy x y`、`type <文本>`、`type @field <文本>`、`wait <文本>`、`observe`、`screenshot`、`back`、`sleep <秒>`、`click_image <模板>`、`logbox/dismisslogbox`、`retry/on_error` 等；变量用 `{{name}}`，可用 `--var key=value` 覆盖。完整字段见 `docs/flows.md`。

命令行：

```bash
phonectl flows                              # 列出可用流程
phonectl run --flow ios-settings --flows profiles/flows.json --device <id> --var bundle=com.apple.Preferences
phonectl diff <run_a> <run_b>               # 对比两次运行
phonectl fanout --flow ios-settings --flows ... --devices id1,id2   # 并发广播到多台
phonectl schedule add ... / list / remove   # 定时任务
phonectl flow-gen "打开设置进入关于手机"       # AI 生成流程（需配置 LLM key）
phonectl flow-js --flow ios-settings --flows ...  # 流程转主机侧 JS（phonectl host-js 可跑）
```

- 运行证据：`<数据目录>/runs/<run_id>/run.json`、`report.md`、截图等。
- 内置 `profiles/flows.json` 的示例流程（`ios-settings` / `android-settings` / `observe-only`）用系统「设置」做无害冒烟；换 App 请复制流程并改 bundle、文案与坐标。`ios-settings.json` / `multi.json` / `soak-interactive.json` 同样用系统「设置」。

---

## 6. 脚本（JS）

- **主机侧 JS（不需要 Agent）**：
  ```bash
  phonectl host-js --file script.js --params '{"a":1}'
  ```
  可用的全局 API（`clickText`、`waitText`、`find`、`tap`、`swipe`、`text`、`press`、`launch`、`ocr`、`screenshot`、`screenText`、`sleep` 等）见 `runtime/js/README.md`。
- **设备侧 Agent JS**（Android Agent APK）：设备墙脚本面板或 `phonectl js --file script.js` 下发，支持 `clickText/waitText/findColor/showFloat/toast/filePush` 等；支持 `--encrypt` 加密下发（`PHONECTL_SCRIPT_KEY`）。
- **群控**：`POST /groups/{name}/scripts/run` 或设备墙勾选多台后下发（`docs/web.md`）。

---

## 7. MCP 对接（让 Cursor / Claude / Hermes 控制设备）

```bash
cd ~/phone-ctl
PHONECTL_TOKEN=<数据目录/token 的内容> .venv/bin/python -m phonectl serve   # 终端 1：控制面/设备墙 8840
PHONECTL_TOKEN=<同一个 token> .venv/bin/python -m phonectl mcp             # 终端 2：MCP 8841 /mcp
```

MCP 配置（Cursor / Claude / Hermes 通用）：

```json
{
  "mcpServers": {
    "phone-ctl": {
      "type": "streamable-http",
      "url": "http://127.0.0.1:8841/mcp",
      "headers": { "X-PhoneCtl-Token": "<PHONECTL_TOKEN>" }
    }
  }
}
```

19 个工具：`devices_list / observe / find / tap_text / tap_text_many / broadcast_action / tap_xy / swipe / type_text / wait_text / run_flow / run_status / flows_list / screenshot / record_start / record_stop / runs_diff ...`（完整列表与 curl 示例见 `docs/mcp.md`）。只绑 `127.0.0.1`，不要暴露公网。

---

## 8. AI 与 Agent 会话

有两套 AI 配置，互不影响：

| 入口 | 写在哪 | 作用 |
|---|---|---|
| 设备墙 `⋯ → AI 设置` | `<数据目录>/llm.json`（0600，只回显尾号） | 设备墙自带 AI 功能（`/api/chat`、`flow-gen` 等） |
| Agent 会话页（DSH）：左下「⋯ 更多」→ 设置（`⌥⌘,`）→ 模型 | `<数据目录>/chat/dsh-home/.credentials.yaml`（0600） | Agent 会话里的模型（默认 DeepSeek） |

Agent 会话页启动（需要本机 Node `^24.22.3` 或 `>=26.13.1`；打包版不自动启动它）：

```bash
export PHONECTL_TOKEN=<token>
export DEEPSEEK_API_KEY=***      # 或在会话页设置里填
./scripts/agent-web.sh           # 默认 8830，日志会打印带一次性 token 的入口 URL
```

- 打包版里：菜单 `PhoneCtl → 打开 Agent 会话`（或设备墙「Agent 会话 ↗」）会**在 app 内新开窗口**打开 8830；每次点击都会关旧窗重开新窗（拿最新 token）；如果 8830 没启动会提示你先跑 `scripts/agent-web.sh`。
- 模型配置：Agent 会话页左下「更多」→「设置」→「模型」→ DeepSeek API 编辑（API 密钥 / Base URL 默认 `https://api.deepseek.com/anthropic` / 模型 `deepseek-flash`、`deepseek-v4-pro`）。也可直接用环境变量 `DEEPSEEK_API_KEY`（`DEEPSEEK_BASE_URL` 不要设成根地址）。
- 会话数据与凭据在 `<数据目录>/chat/`；详见 `docs/agent-chat.md`。

---

## 9. 管理员：发布新版本

一条命令（默认 Electron 窗口壳 `--client`）：

```bash
cd ~/phone-ctl
export ELECTRON_MIRROR=https://npmmirror.com/mirrors/electron/   # 国内可选
bash scripts/release.sh --client --notes "本版说明"
```

- 前置：`.venv` 已装 `pyinstaller`、`packaging/desktop/electron` 已 `npm install`、内置二进制已按 `packaging/desktop/bins.lock.json` 获取（`packaging/desktop/fetch_bins.py --fetch`；仓库 `third_party/bin/` 只是本机缓存，发版会自动校验/补齐）。**打包前确认磁盘 ≥3GB 可用**（不足会 `codesign`/`hdiutil` 失败）。
- 产物在 `dist/releases/v<版本>/`：`PhoneCtl-<版本>.dmg`、`docs-site/`、`release-manifest.json`、`SHA256SUMS`；加 `--apk` 出 Android APK。
- 构建后自动跑两类验收：`tools/client-smoke.py`（挂 dmg + cwd=/ + 干净数据目录 + PATH 剥空起 serve 验端点/内置资源）与 `tools/electron-smoke.py`（壳结构、边车自检、隐藏窗口真启动、退出后端口释放）。
- 选项：`--version` 改版本号（当前 `0.1.0`）、`--sign-identity`（默认 ad-hoc；有 Developer ID 证书才能否掉「未验证开发者」提示）、`--notarize --keychain-profile`（需 Apple 开发者账号）、`--no-dmg`、`--no-docs`、`--no-gate`（跳门禁）、`--dry-run`。完整选项与发前核对表见 `docs/release.md`。
- 发出去的 dmg 使用说明要写清：**首次右键打开**、数据目录位置、服务只监听本机。
- 更新：`.env`/环境设 `PHONECTL_UPDATE_MANIFEST=<release-manifest.json 的 URL 或路径>` 后，客户端「⋯ → 关于」可检查/下载更新（打包版才有「安装并重启」）。细节 `docs/desktop.md §5`、`docs/upgrade.md`。
- Windows：打包脚本见 `packaging/desktop/build_win.py` 与 `docs/release.md` 第 8 节；需在 Windows x64 上构建并实测（当前未真机验收）。

---

## 10. 数据目录、日志、备份与升级

数据目录（桌面版默认 `~/Library/Application Support/phone-ctl/`；源码态可 `PHONECTL_DATA` 覆盖）：

| 文件/目录 | 内容 |
|---|---|
| `token` | 控制面访问令牌（0600） |
| `llm.json` | 设备墙 AI 设置（0600，不回显明文） |
| `profiles/`、`templates/` | 流程与模板（首次启动从包内铺入，不覆盖已有） |
| `runs/` | 每次流程运行的证据（run.json / report.md / 截图） |
| `chat/` | Agent 会话（DSH）数据与凭据（0600） |
| `desktop-serve.log` / `desktop-launch.log` / `desktop-update.log` | 边车、启动器、更新的日志 |
| `updates/` | 已下载待安装的更新包 |

常用命令：

```bash
APP=/Applications/PhoneCtl.app/Contents/Resources/bin/phonectl
$APP client status        # 版本/更新/自检一屏
$APP client doctor        # 环境自检（缺项看这里）
$APP client logs          # 看 desktop-serve.log 尾部
$APP client stop/restart  # 停/重启控制面
phonectl backup <zip>     # 备份数据目录（SQLite 一致性快照 + 配置 + manifest）
phonectl restore <zip>    # 恢复（校验 manifest/路径/sha256）
phonectl diag             # 生成脱敏诊断包
phonectl upgrade --check  # 检查更新；数据迁移见 docs/upgrade.md
```

---

## 11. 常见问题

| 现象 | 处理 |
|---|---|
| 首次双击打不开/提示未验证开发者 | 右键 `PhoneCtl.app` → 打开；仍拦则 `xattr -dr com.apple.quarantine /Applications/PhoneCtl.app` |
| iPhone 一直「需修复 / 连不上」 | 点设备卡「WDA 修复引导」：按步骤在 iPhone 信任开发者证书，或 `phonectl repair --rebuild`；如果提示设备未注册到团队，会自动走 CoreDevice（免 Xcode，iOS 26 无文字输入） |
| 设备墙没有设备 | 手机解锁并信任电脑/USB 调试；查看顶部环境自检横幅；iPhone CoreDevice 需 USB 配对 |
| 菜单「打开 Agent 会话」提示服务没启动 | 打包版首次点击会自动拉起内置服务（Node 24 + DSH 随包，等 5~10 秒）；超时看 `<数据目录>/agent-web-service.log` 与 `chat/agent-web.log`。源码态需在仓库跑 `scripts/agent-web.sh` |
| Agent 会话页看不到模型设置 | 左下角「更多」（当前菜单里只有「设置」）→ 设置 → 模型；不要找「登录」（已隐藏，我们用 API Key） |
| Web 自动化窗口不见了 | 默认隐藏；`PHONECTL_ELECTRON_WEB_WINDOW=1` 启动出现菜单项；或者用外部 Chrome + `PHONECTL_WEB_CDP_URL` |
| 打包失败：`hdiutil ... 无剩余空间` / `codesign internal error` | 磁盘不足；清出 ≥3GB 后重跑 |
| 旧 dmg 挂载卷太多 / 端口被旧实例占 | 退出系统里旧的 PhoneCtl 实例并推出旧卷；`lsof -i tcp:8840` 查占用 |
| token 无效 | 右上「⋯」粘贴当前 `<数据目录>/token` 内容；或 `$APP client open` 取带 token 的地址 |

---

## 12. 管理员 / 厂商备忘

- 当前版本仍是 `0.1.0`（发新版可 `--version 0.2.0` 或改版本号）。
- 授权签发/计费/审计等 `services/*` 是独立部署的轻服务（不在桌面客户端包内），见 `services/licensing/README.md`。

---

## 13. 文档索引（按主题查）

| 想了解 | 看哪个文件 |
|---|---|
| 桌面客户端（安装/菜单/更新/打包） | `docs/desktop.md` |
| 设备墙 Web 功能与 HTTP 接口 | `docs/web.md` |
| 流程语法/录制/证据 | `docs/flows.md` |
| 主机侧/设备侧 JS 脚本 | `runtime/js/README.md` |
| MCP 配置与工具清单 | `docs/mcp.md` |
| Agent 会话页（DSH） | `docs/agent-chat.md` |
| iPhone（WDA / CoreDevice） | `docs/ios.md`、`docs/ios-hid.md` |
| Android（adb / Agent） | `docs/android.md` |
| Web CDP 驱动 | `docs/web-driver.md` |
| macOS PC 驱动 | `docs/pc-driver.md` |
| 感知与视觉（OCR/找图/YOLOX） | `docs/perceive.md`、`docs/vision.md` |
| 会话/队列/远程/主控分控 | `docs/queue.md`、`docs/remote.md`、`docs/subcontrols.md` |
| 发布与升级 | `docs/release.md`、`docs/upgrade.md` |
| 云服务部署与运维 | `docs/deploy.md`、`docs/postgres.md`、`docs/gateway.md`、`docs/cluster.md`、`docs/backup.md` |
| 各服务接口（授权/计费/审计/云控等） | `services/*/README.md`（授权服务见 `services/licensing/README.md`） |
| 开源选型 | `docs/oss-choices.md` |
| 开发者指南（代码地图/架构/扩展/测试/打包） | `docs/developer.md` |

文档站：用浏览器打开 `dist/releases/v0.1.0/docs-site/index.html`（或 `.venv/bin/python tools/docs-site/build.py --out dist/docs-site` 重新生成后看 `dist/docs-site/index.html`）。
