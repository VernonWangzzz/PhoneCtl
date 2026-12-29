# PhoneCtl 开发者指南

面向要改代码、加驱动/流程/工具、跑测试、打包发布的开发者。用户和管理员请先看 [`docs/guide.md`](guide.md)。

> 约定：坐标一律归一化 `0..1`；所有单测不需要真机；二进制与私钥不入客户端包；提交前跑 `bash scripts/ci.sh`（至少 `make test`），改文档后重新生成 docs-site。

---

## 1. 环境与初始化

```bash
cd ~/phone-ctl
/opt/homebrew/bin/python3.13 -m venv .venv
.venv/bin/pip install -e ".[dev]"      # 可选 extras：postgres / train（见 pyproject.toml）

.venv/bin/python -m phonectl --help    # 全部子命令
make lint                              # compileall -q phonectl
make test                              # pytest -q（全量，约 3 分钟）
make test-android                      # Android Agent JVM 单测（需 gradle/Android SDK，缺则 skip）
bash scripts/ci.sh                     # 等价 CI 门禁：清环境变量 + compileall + pytest + Android 单测
SKIP_ANDROID=1 bash scripts/ci.sh      # 跳过 Android
```

**测试前务必清环境变量**（`scripts/ci.sh` 已统一 unset；手动跑 pytest 也建议 `env -u ...`）：`DEEPSEEK_API_KEY/DEEPSEEK_BASE_URL`、`PHONECTL_TOKEN`、`PHONECTL_DATA`、`PHONECTL_HTTP_PORT`、`PHONECTL_VISION_URL`、`PHONECTL_PROXIES`、`IPHONE_USE_DIR`、`PHONECTL_APP_REPO`、`PHONECTL_EMBED_VISION`、`PYTHONPATH` 等。否则会出现“本机在跑的服务/真实 LLM 把单测结果带偏”的假失败。

常用本地命令：

```bash
.venv/bin/python -m phonectl serve               # 控制面+设备墙 127.0.0.1:8840
.venv/bin/python -m phonectl mcp                 # MCP streamable-http 127.0.0.1:8841/mcp
bash scripts/start-all.sh / stop-all.sh          # 一键起/停 serve + mcp + Agent 会话页(8830)
bash scripts/agent-web.sh                        # DSH Agent 会话页（需 Node ^24.22.3 / >=26.13.1）
```

数据目录：桌面版/默认 `~/Library/Application Support/phone-ctl/`（`PHONECTL_DATA` 可改；源码态也共用）。token 在 `<数据目录>/token`。

---

## 2. 代码地图

```
phonectl/                  Python 核心包（CLI + 控制面 + 驱动 + 感知 + 流程）
  __main__.py / cli.py     CLI 入口：所有子命令注册（devices/observe/find/tap-text/run/serve/mcp/client/license/...）
  config.py                Config：data_root、profiles/templates 路径解析、冻结态 `_MEIPASS` 资产铺入（`_seed_from_bundle`）
  models.py                Pydantic 模型：Device / Observation / BBox / LocateResult / StepResult / RunResult
  service.py               AppState：组装 DevicePool + PerceiveChain + FlowEngine + runs/录制/定时；run_flow/fanout
  actions.py               点按/滑动/输入等动作实现（归一化坐标 → 像素映射、清洗）
  devices/
    pool.py                DevicePool：一个设备同一时刻只允许一个 run（独占 lease；Busy 异常）
    drivers/base.py        Driver Protocol（list_devices/observe/screenshot/tap/swipe/type_text/press/launch/...）
    drivers/{wda,coredevice,adb,agent,web,pc,hid}.py   各平台驱动
    drivers/composite.py   CompositeDriver：多平台路由 + 降级（WDA needs_repair → CoreDevice）
    factory.py             按配置/环境组装驱动（PHONECTL_WEB_CDP_URL、PHONECTL_PC_DRIVER 等）
    capture*.py / *_stream.py / scrcpy_stream.py  截图与推流（WDA MJPEG、scrcpy+ffmpeg、CoreDevice PNG）
    coredevice_hid.py / hid_*.py / wincenter_hid.py  HID/USB 路线（研究性，见 docs/ios-hid.md）
  perceive/                Perceiver 协议 + 链：tree.py（节点树） / ocr.py（macOS Vision） / ocr_remote.py（HTTP OCR）
                           / template.py（OpenCV 找图） / vlm.py（可选，带预算） / chain.py（降级链 ordering）
  flows/
    schema.py              流程 JSON 解析/校验（Pydantic：Flow/Step/Retry；validate_flow/load_flows_file）
    engine.py              FlowEngine：按步执行、变量渲染、重试/on_error、每步落证据、定位失败不盲点
    recorder.py / shared_recorder.py   录制（点击/滑动/输入 → 步骤）
    jsgen.py               流程 → 主机侧 JS（phonectl flow-js）
  evidence/                EvidenceSession（run 目录：run.json/report.md/shots）、diff.py（runs diff）
  server/
    app.py                 create_app()：FastAPI 控制面（REST+SSE+设备墙静态页+OpenAPI 描述）
    mcp.py                 MCP streamable-http server（19 个工具；X-PhoneCtl-Token）
    openapi.py             OpenAPI 3.1 描述/示例
    security.py            token 校验 / master-only / 租户 key
  agents/                  Agent RPC v1 服务端：registry.py（路由/调用/事件）、queue.py（任务队列+sticky 绑定）、stream.py
  ai/                      LLM 客户端（OpenAI 兼容）、llm.json 设置（0600）、流程生成/聊天
  client_*.py              桌面客户端：client_cmd（命令面）、client_launcher（原生启动）、client_info（status）、
                           client_update（mac/win 更新交接脚本）、client_deps
  doctor.py                doctor/自检（CLI/HTTP/UI 共用；内置二进制/平台检查）
  bins.py                  ensure_bundled_path / resolve（内置 adb/ffmpeg/node 等 PATH 注入）
  pmd3.py                  pymobiledevice3 代理（冻结态 `phonectl pmd3 -- <args>`）
  embedded_vision.py       serve 进程内线程自启内置视觉服务（8850）；PHONECTL_VISION_URL 覆盖
  wda_guide.py             iPhone WDA 修复引导诊断（分类/步骤/动作）
  platform 额外模块：gateway.py（sticky 网关）、cluster/（多副本 presence/events）、coord.py（Redis 锁）、
    db.py（SQLite/Postgres 双后端）、metrics.py（/metrics）、tls.py、backup.py、upgrade.py、pg_migrate.py、
    subcontrols.py、remote/、scheduler/、script_crypto.py、js_host.py（主机 JS Node 桥）、mcp_client.py、retention.py、ui_templates.py
web/                       设备墙前端（纯静态 JS 模块，无构建步骤）：index.html + css/ + js/*.js
  js/{main,store,api,devices,flows,scripts,chat,files,inspector,runs,schedules,dock,shortcuts,wda-guide,client-banner,client-about,client-settings,...}.js
runtime/js/                主机侧 JS 运行时（host_bridge.js Node vm 沙箱 API）+ phonectl.d.ts（TS 类型）+ compat_aliases.js
agents/android/            Android Agent APK（Kotlin/Gradle：Rhino JS 引擎、无障碍服务、MediaProjection 推流、IME、文件桥）
services/                  轻服务（各自 README）：licensing（离线/在线授权+管理台）、vision（RapidOCR+YOLOX HTTP）、
                           cloud（多租户）、billing、audit、market、network
packaging/desktop/         桌面打包：build_app.py（PyInstaller 边车）、build_electron.py（Electron 壳→dmg）、
                           electron/{main.js,preload.js,package.json}、build_win.py、bins.lock.json、fetch_bins.py
packaging/android/         Agent APK 变体/打包（make_variant.py、keystore 不入库）
profiles/                  默认流程/模板/Agent 会话 patch & skills（首次运行铺到数据目录）
scripts/                   start-all/stop-all/agent-web/ci/release/bootstrap/build-app
tools/                     client-smoke.py、electron-smoke.py、web-e2e.py、soak*.py、bench-*.py、docs-site/、yolo-train/ 等
tests/                     约 160 个测试文件（pytest）；conftest.py 的 FakeDriver 是单测基座
docs/                      全部文档（来源 .md；docs-site 由 tools/docs-site/build.py 生成）
```

---

## 3. 核心架构与数据流

```
CLI / HTTP(FastAPI) / MCP(19 tools) / 群控 / 定时 / Agent RPC
        │
        ▼
AppState (phonectl/service.py)  ── config: Config(data_root, profiles_dir, templates_dir, token, ...)
        ├── DevicePool (lease 互斥；refresh 汇总各驱动设备状态 ready/locked/needs_repair/offline)
        │       └── CompositeDriver → WdaDriver / CoreDeviceDriver / AdbDriver / AgentDriver / WebCdpDriver / PcDriver
        ├── PerceiveChain: TreePerceiver → OcrPerceiver(Vision 或 RemoteOcr) → TemplatePerceiver → VlmPerceiver
        ├── FlowEngine: 解释 profiles/*.json 步骤 → 调用 actions / 驱动 / 感知 → 落 EvidenceSession 证据
        ├── Recorder / schedules / agent registry & queue / 多租户 / 审计
        └── runs 目录（<data_root>/runs/<run_id>：run.json、report.md、shots/）
```

- **驱动协议**（`phonectl/devices/drivers/base.py`）：统一归一化坐标；`list_devices/observe/screenshot/tap/swipe/type_text/press/launch/repair/...`。WDA 不可用（未信任/未注册）时 `CompositeDriver` 自动降级 CoreDevice；`coredevice` 缺少的能力（如 iOS 26 无 HID 文本）会明确报错。
- **感知链**：节点树命中优先；OCR 有 macOS Vision 与远端 RapidOCR（内置服务 8850 或 `PHONECTL_VISION_URL`）；模板找图 OpenCV 多尺度；VLM 仅在配置/预算内使用。定位失败 → `LocateError`，绝不盲点。
- **流程引擎**：`parse_flow` 校验 → `render` 变量 → 每步执行 + 自动截图/observe 证据；支持 `retry/on_error/watch`；`[A]` 这类断言步骤（见 docs/flows.md）。
- **Agent RPC v1**（`docs/protocol/agent-v1.md`）：设备端主动 WS 连 `/agent/v2/ws?token=...`，文本 JSON（hello/call/result/event）+ 20B 头二进制帧（截图/流）；`phonectl/agent_protocol.py`、`agents/registry.py` 实现。
- **多副本扩展**（本地默认不启用）：`db.py` 支持 `PHONECTL_DB_BACKEND=postgres`；`cluster/` presence/events；`gateway.py` sticky 路由；`coord.py` Redis leader 锁/队列原子领取；`queue.py` Agent 任务队列 + sticky 设备绑定。
- **配置解析三态**：`env > cwd(仅可写) > data_root`；冻结态**一律不看 cwd**，从 `_MEIPASS` 铺默认 `profiles/`、`templates/`（不覆盖已有）。

---

## 4. 开发 / 调试工作流

1. **改代码 → 快速验证**：
   ```bash
   .venv/bin/python -m pytest -q tests/test_flows.py tests/test_web.py   # 只跑相关
   .venv/bin/python -m pytest -q                                         # 全量（约 3 分钟）
   ```
2. **起服务手测**：
   ```bash
   .venv/bin/python -m phonectl serve        # 设备墙 http://127.0.0.1:8840/?token=$(cat "$HOME/Library/Application Support/phone-ctl/token")
   .venv/bin/python -m phonectl mcp          # 给 Cursor/Claude/Hermes 接 MCP
   curl -s http://127.0.0.1:8840/health
   ```
   接口文档：运行中 `http://127.0.0.1:8840/docs`（Swagger）与 `/openapi.json`；对外契约快照 `docs/contracts/openapi-core.json`（**只能加、不能删/改名**，`tests/test_openapi_contract.py` 守护）。
3. **前端 E2E**（headless Chrome + CDP，不动你的 Chrome）：
   ```bash
   .venv/bin/python tools/web-e2e.py --url http://127.0.0.1:8840 --token "$(cat "$HOME/Library/Application Support/phone-ctl/token")" \
       --out /tmp/wall.png --expect-cards 1 --click-tab inspector
   .venv/bin/python tools/web-e2e.py --help   # --client-ui / --wda-guide 等预设场景
   ```
   断言卡片数、无 `console.error`、无横向溢出；截图 `--out`。
4. **打包验收**（构建产物级）：
   ```bash
   .venv/bin/python tools/client-smoke.py --dmg dist/releases/v0.1.0/PhoneCtl-0.1.0.dmg --json
   .venv/bin/python tools/electron-smoke.py --dmg dist/releases/v0.1.0/PhoneCtl-0.1.0.dmg --json
   ```
   覆盖：dmg 结构/许可/边车冻结自检、隐藏窗口启动 `/health`、内置视觉与 CDP 端口、退出后端口释放。
5. **单测怎么写**：用 `tests/conftest.py::FakeDriver`（内存设备、记录 taps/swipes/typed）或临时 `FastAPI TestClient(create_app(state, token))`；真机/外部依赖场景一律 fake 或跳过（Postgres 用 `PHONECTL_TEST_POSTGRES_DSN`、Redis/Helm 有则跑无则 skip）。回归测试名直接写行为（如 `test_frozen_wda_uses_pmd3`）。
6. **本地日志**：`~/Library/Application Support/phone-ctl/{desktop-serve.log,desktop-launch.log,desktop-update.log}`；`phonectl client logs`；`phonectl diag` 生成脱敏诊断包；`/debug/pumps`、`/metrics` 辅助排查。
7. **文档站**：
   ```bash
   .venv/bin/python tools/docs-site/build.py --out dist/docs-site
   .venv/bin/python -m pytest -q tests/test_docs_site.py
   ```
   新增文档：`docs/*.md` 自动进首页网格；侧边栏需在 `tools/docs-site/build.py::GROUPS` 里登记。

---

## 5. 扩展点（怎么做新东西）

| 目标 | 改哪里 | 别忘了 |
|---|---|---|
| 新平台 Driver | 新建 `phonectl/devices/drivers/<x>.py` 实现 `Driver` 协议；注册到 `factory.py` / `CompositeDriver` | 归一化坐标、`repair`、`locked`、fake 单测；`docs/ios.md`、`docs/android.md` 等平台文档更新 |
| 新流程操作 op | `phonectl/flows/schema.py`（Step 字面量/校验）+ `phonectl/flows/engine.py`（执行） | 需要时补 `jsgen.py` 生成兼容、`docs/flows.md`、单测（FakeDriver 断言坐标） |
| 新 MCP 工具 | `phonectl/server/mcp.py` 工具注册 + 执行函数 | `docs/mcp.md`、`profiles/skills/`（Agent 规程）、测试 `tests/test_mcp.py` |
| 新 HTTP 路由 | `phonectl/server/app.py::create_app` 内 `@app.get/post` | 加 `Depends(auth)`；`_require_master` 如需 master-only；更新 `docs/web.md`/`docs/contracts/openapi-core.json`（只增不删）；OpenAPI 描述 `openapi.py` |
| 新前端功能 | `web/js/<module>.js` 导出 `initXxx`，在 `web/js/main.js` 初始化；`index.html` 加节点；`web/css/` | 用 `$('id')`/`api()`/`toast()` 封装；`tools/web-e2e.py` 加断言；无构建步骤 |
| 新内置二进制/资产 | `packaging/desktop/bins.lock.json`（url/sha256/size/kind）+ `packaging/desktop/fetch_bins.py --fetch --platform ...` + `packaging/desktop/build_app.py::bundle_data_args()` | `THIRD_PARTY_LICENSES.md`、`docs/oss-choices.md`、`tests/test_bins.py`/`tests/test_licenses.py`、`docs/desktop.md §2` |
| 新桌面壳行为/菜单/环境变量 | `packaging/desktop/electron/main.js`（`childEnv` 注入边车环境；菜单模板） | `tests/test_electron_shell.py` 静态断言；`docs/desktop.md`；改了壳要重打 dmg 才生效 |
| 新轻服务/接口 | `services/<name>/{app.py,store.py,README.md}` + `docker-compose.yml` + `pyproject`/依赖 | 管理台放 `admin.html`；`docs/deploy.md` 表；服务单测（`tests/test_<name>*.py`） |
| 新客户端命令 | `phonectl/cli.py` 的 `sub.add_parser` + `cmd_xxx`；client 子命令在 `phonectl/client_cmd.py` | 退出码约定（0 成功/1 业务失败/2 用法）；`tests/test_client_cli.py` |
| Android Agent 功能 | `agents/android/app/src/main/java/io/...`（Kotlin）+ 单元测试 | 改协议同时更新 `docs/protocol/agent-v1.md`、`phonectl/agent_protocol.py`；构建 APK 走 `packaging/android` |

---

## 6. 冻结态 / 打包的坑（务必看）

- **二进制不入 git**：`third_party/bin/`、`packaging/desktop/electron/{node_modules,out}/`、`out/`、`dist/`、`packaging/android/keystores/*` 都在 `.gitignore`。按 `bins.lock.json` 构建期 `fetch_bins.py --fetch` 下载 + sha256 校验；缺件/校验失败直接失败，不降级。
- **冻结态 `sys.executable` 就是 phonectl 本体**：
  - pymobiledevice3 一律走 `phonectl/pmd3.py::cmd()`（`phonectl pmd3 -- <args>`），不要直接 `python -m pymobiledevice3`——否则冻结后失效。
  - 内置 iPhone-use 的 worker 用 `[sys.executable, "…/wda_setup.py", "--worker"]`：`phonectl/cli.py::main()` 有 `.py` shim（首参是存在的 `.py` 时等价 `run-py`），新增类似调用点也要用 `run-py` 兼容路径。
  - 视觉服务在 `serve` 进程内线程自启 8850（`embedded_vision.py`），`PHONECTL_EMBED_VISION=0` 关闭；`PHONECTL_VISION_URL` 可覆盖为外部服务。
- **资源路径**：冻结后 `WEB_DIR=parents[2]/web`、`js_host.py:parents[1]/runtime/js` 命中 `_MEIPASS/web`、`_MEIPASS/runtime/js`；`bundle_data_args()` 控制打进包的目录（web/runtime/js/profiles/templates/iphone-use/assets-bin/assets-scrcpy/licenses）。**别用 `--collect-all rapidocr` 不管 torch**：会拉进 459MB 训练依赖 → 已 `--exclude-module torch/torchvision/torchaudio/onnx/jedi/IPython/psycopg/matplotlib`。
- **Electron 壳**：单实例锁（验收要独立 `--user-data-dir`）；退出时 `sidecar.on('exit')` 必须 `app.quit()`（否则更新重启被单实例锁挡）；验收可用 `PHONECTL_ELECTRON_NO_WINDOW=1`；Agent 会话窗口每次点击重开（一次性 token）；「新建 Web 自动化窗口」菜单默认隐藏；CDP 9333（`PHONECTL_ELECTRON_CDP_PORT`）。
- **更新替换不在本进程做**：macOS `handoff-update.sh`、Windows `handoff-update.ps1`；只验 `codesign --verify --deep --strict` + Identifier/Team（当前 ad-hoc）。
- **磁盘**：打包前留 ≥3GB，否则 `hdiutil create failed / 无剩余空间`、`codesign internal error`、连带 `test_build_dmg_contains_readme` 失败。
- **单测污染**：`tests/test_remote_ocr_perceiver.py`、`test_electron_shell.py` 等对 `PHONECTL_*` 环境敏感——按 `scripts/ci.sh` 清环境变量跑。
- **Windows/Linux**：Windows 脚手架在 `packaging/desktop/build_win.py` / `docs/release.md` §8（需 Windows 实机验证，见 `docs/release.md` §8）；macOS dmg 当前只构建 arm64。

---

## 7. 测试地图

- 总数基线：**约 857 passed / 36 skipped**（2026-12-28）。skipped 多为环境依赖（Postgres/Redis/Helm/真机未连接等）。
- 常用分组：
  - 核心：`test_actions.py`、`test_chain.py`、`test_flows*.py`、`test_evidence*`、`test_service*`、`test_pool*`
  - 驱动：`test_adb*.py`、`test_agent*.py`、`test_coredevice_driver.py`、`test_web_driver.py`、`test_pc_driver.py`、`test_wda*.py`、`test_capture*.py`
  - 控制面/接口：`test_web.py`、`test_openapi_contract.py`、`test_client_api.py`、`test_wda_guide.py`、`test_agent_gateway.py`
  - 客户端：`test_client_cli.py`、`test_client_launcher.py`、`test_client_update.py`、`test_client_smoke.py`、`test_electron_shell.py`
  - 打包/资产：`test_desktop_packaging.py`、`test_bins.py`、`test_licenses.py`、`test_windows_client.py`、`test_embedded_bundle.py`
  - 服务：`test_licensing*.py`、`test_cloud*.py`、`test_billing*.py`、`test_audit*.py`、`test_market*.py`、`test_metrics.py`、`test_tls_and_helm.py`
  - 前端/文档：`test_docs_site.py`、`test_js_types.py`
- 环境门控跳过变量：`PHONECTL_TEST_POSTGRES_DSN`（真实 PG）、`PHONECTL_REDIS_URL`/Docker 相关、helm/tsc/gradle 可执行文件存在性、`DEEPSEEK_API_KEY`（LLM 真调用测试）。CI（`.github/workflows/ci.yml`）等价 `scripts/ci.sh`。
- 改行为请同时加/改单测；改打包/许可请跑一次真实 `release.sh --client --no-gate` 的 smoke。

---

## 8. 提交与文档约定

- 小步提交，message 说明「改了什么 + 验证了什么」（如 `fix(desktop): 冻结态 WDA 启动 shim — tests/test_embedded_bundle.py…`）。
- 改用户可见行为 → 更新 `docs/guide.md` / `docs/desktop.md` 等对应专题 + `README.md` 末尾追加一条变更记录（含验证数字）；docs-site 导航在 `tools/docs-site/build.py::GROUPS`。
- 不提交：二进制、`node_modules`、`dist/`、keystore、厂商私钥与 license 数据库（见 `.gitignore`）。
- 版本号当前 `0.1.0`；发版 `bash scripts/release.sh --client --notes "..."`（详见 `docs/release.md`）。
- 用户验收口径（本项目历史习惯）：改动要有真实证据（命令输出/curl/headless E2E/真机截图），不只“跑通单测”；不能确认的事写清楚限制。

---

## 9. 已知限制 / 技术债

- 无 Apple Developer ID 证书 → 目前 ad-hoc 签名、未公证（`spctl` rejected，首次需右键打开）；notarytool 流程代码有但未实测。
- Windows 客户端：打包链/自动更新/`client-smoke --zip`/`release.sh --win-zip`/`build-win.ps1` 已落地并单测，**未在 Windows 真机/VM 出包与实测**；Windows 上 iPhone 路线（M4.6）未做。
- macOS 只构建 arm64；Intel 未配资产。
- Agent 会话页（DSH）在打包版随包内置（`Resources/agent/dsh`，`prepare_agent.py` 按 `agent.lock.json` 用 npm 装 `@deepseek-ai/dsh@0.4.0-alpha.1` + fork 插件，裁剪 libreoffice-kit/sherpa 约 404MB）；首次点「Agent 会话」由 Electron 懒启动 `phonectl agent-web`（起 MCP 8841 + dsh 8830），退出随 app 停。构建前需先跑 `python3 packaging/desktop/prepare_agent.py`（`build_electron.py` 会在缺件时自动跑）。
- 部分研究性模块未产品化：IDEA 插件骨架未跑 Gradle/未进 IDEA 验证；S0 HID/USB 路线仅计划+仿真；Windows Agent/鸿蒙暂缓。
- 性能数字随机器浮动；真实设备测试依赖 `tools/soak-real.py`。

---

## 10. 参考索引

- 总手册：`docs/guide.md`
- 协议：`docs/protocol/agent-v1.md`、`docs/contracts/openapi-core.json`
- 专题：见 `docs/guide.md` 第 14 节文档索引表
- 模块源码头部注释 + 测试是最终行为依据；有疑问先读对应 `tests/test_*.py`。
