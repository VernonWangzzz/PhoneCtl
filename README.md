# PhoneCtl

**PhoneCtl** 是一套以 Python 为核心的开源手机自动化工具链：多设备驱动（iOS / Android / PC / Web）→ 多通道感知（控件树 / OCR / 找图找色 / 目标检测 / VLM）→ 流程引擎 → 自然语言生成流程 → MCP / REST 对外提供能力。附带 Web 设备墙、Android 端 Agent APK、ESP32 HID 固件与 Electron 桌面客户端。

[English summary](#english)

> 使用向导：[`docs/guide.md`](docs/guide.md)　开发者指南：[`docs/developer.md`](docs/developer.md)　完整文档列表见 [`docs/`](docs/)

## 主要能力

| 模块 | 说明 |
|---|---|
| **设备驱动** | iOS（WebDriverAgent / iPhone-use、CoreDevice 免 Xcode）、Android（ADB、scrcpy 画面流、无障碍 Agent）、PC（macOS 屏幕/键鼠）、Web（Playwright/Electron CDP） |
| **多通道感知** | 控件树（Tree）、OCR（macOS Vision / RapidOCR）、模板找图找色（OpenCV）、YOLOX 目标检测、可选 VLM，按顺序降级 |
| **流程引擎** | JSON 流程（点击/输入/滑动/等待/断言/分支/重试/on_error），录制器，运行证据（run.json / report.md / 截图 / diff） |
| **脚本与 Agent** | Android 端 Rhino JS 脚本运行时（支持加密下发）、独立 Agent APK、控制面 WebSocket RPC |
| **AI 能力** | 自然语言生成流程（nl2flow）、对话式设备操作 Agent（可选接入 DeepSeek 等 LLM） |
| **MCP / REST / SDK** | MCP stdio server、FastAPI 控制面、Python / TypeScript / Java SDK |
| **Web 设备墙** | 多设备实时画面、同步操作、录制编辑、流程/脚本/定时任务/AI 面板 |
| **多机与集群** | 多控制面副本（PostgreSQL + Redis）、网关、分控（subcontrol）、任务队列、审计 / 计费等可选服务 |
| **桌面与固件** | Electron 桌面客户端（macOS/Windows 打包脚本）、ESP32 BLE/USB HID 固件骨架、iOS 签名向导工具 |

详细能力与端到端使用路径见 [`docs/guide.md`](docs/guide.md)。

## 快速开始

环境要求：**Python 3.11+**（推荐 3.13）。iOS 需要完整版 Xcode 与 [iPhone-use](https://github.com/zhongerxin/iPhone-use)；Android 需要 `adb`（以及可选的内置 `scrcpy-server`）；Linux 上的部分能力未完整验证。

```bash
git clone git@github.com:VernonWangzzz/PhoneCtl.git ~/phone-ctl
cd ~/phone-ctl

python3.13 -m venv .venv
.venv/bin/pip install -e ".[dev]"

.venv/bin/python -m pytest -q              # 单元测试（不需要真机）
.venv/bin/python -m phonectl devices       # 列出已连接设备
.venv/bin/python -m phonectl observe       # 观察屏幕（控件树 + 文本 + 截图）
.venv/bin/python -m phonectl find "设置"    # 定位元素（自动降级链）
.venv/bin/python -m phonectl tap-text "设置" # 定位后点按（定位失败不会盲点）
```

一键启动 / 停止控制面、MCP 与 Agent 会话页：

```bash
bash scripts/start-all.sh     # 控制面 :8840 + MCP :8841 + Agent 会话页 :8830
bash scripts/stop-all.sh
```

新机器一键体检并安装依赖：`bash scripts/bootstrap.sh`（先 `--check` 可只体检）。

配置：复制 [`.env.example`](.env.example) 为 `.env` 并填入自己的 token / 密钥；可选能力（AI 对话）需配置 `DEEPSEEK_API_KEY`。所有内置 token 与脚本加密密钥都应在部署时自行生成，仓库不包含任何可用凭据或私钥。

## 目录结构

```
phonectl/        Python 包：CLI、控制面服务、设备驱动、感知链、流程引擎、AI、MCP、集群与数据库层
web/             Web 设备墙与 H5 设计器前端
agents/android/  Android Agent APK（Kotlin，无障碍服务 + Rhino JS 运行时）
services/        可选微服务：cloud / billing / audit / licensing / market / vision / network
sdk/             Python / TypeScript / Java SDK
packaging/       桌面客户端（Electron + PyInstaller 边车）与 Android 变体打包脚本
firmware/        ESP32 BLE/USB HID 固件骨架与主机端协议测试
runtime/js/      JS 脚本宿主与类型定义
profiles/        内置流程、配置模板与 MCP 技能
examples/        示例流程与脚本
tools/           开发/验收/签名/激活/冒烟测试工具
tests/           单元与集成测试（pytest）
docs/            使用、开发、协议与选型文档
deploy/          Docker Compose / Helm / Nginx / Caddy 部署示例
third_party/     随仓库分发的第三方源码（iPhone-use 精简副本、scrcpy-server）
```

## 文档

- 总使用指南：[`docs/guide.md`](docs/guide.md)
- 开发者指南：[`docs/developer.md`](docs/developer.md)
- 架构与协议：[`docs/protocol/agent-v1.md`](docs/protocol/agent-v1.md)、[`docs/flows.md`](docs/flows.md)、[`docs/perceive.md`](docs/perceive.md)、[`docs/mcp.md`](docs/mcp.md)
- 平台说明：[`docs/ios.md`](docs/ios.md)、[`docs/ios-hid.md`](docs/ios-hid.md)、[`docs/android.md`](docs/android.md)、[`docs/pc-driver.md`](docs/pc-driver.md)、[`docs/web.md`](docs/web.md)
- 部署与客户端：[`docs/deploy.md`](docs/deploy.md)、[`docs/cluster.md`](docs/cluster.md)、[`docs/desktop.md`](docs/desktop.md)、[`docs/release.md`](docs/release.md)
- 开源选型与第三方许可：[`docs/oss-choices.md`](docs/oss-choices.md)、[`THIRD_PARTY_LICENSES.md`](THIRD_PARTY_LICENSES.md)

## 合规与使用边界

- 本项目仅用于**你拥有或已获得明确授权**的设备与应用的自动化、测试与辅助操作。
- 使用前请遵守所在地区法律法规、目标应用的条款与隐私政策；不要用于未授权的访问、批量注册、绕过风控等用途。
- 仓库不附带任何真实设备标识、账号凭据、私钥或个人信息。

## 参与贡献

欢迎 issue / PR，请先阅读 [`CONTRIBUTING.md`](CONTRIBUTING.md)。安全问题请按 [`SECURITY.md`](SECURITY.md) 私下报告。

## 许可证

本项目以 [MIT License](LICENSE) 开源。第三方组件许可见 [`THIRD_PARTY_LICENSES.md`](THIRD_PARTY_LICENSES.md)。

---

<a id="english"></a>

## English

**PhoneCtl** is an open-source phone automation toolkit written in Python: multi-device drivers (iOS / Android / PC / Web), a perception chain (accessibility tree, OCR, template matching, YOLOX detection, optional VLM), a JSON flow engine, natural-language flow generation, MCP/REST APIs, a web device wall, an Android agent APK, and an Electron desktop client.

Requirements: Python 3.11+ (3.13 recommended). Install with `pip install -e ".[dev]"`, run tests with `pytest -q`, and start the control plane with `python -m phonectl serve` (or `bash scripts/start-all.sh`). See [`docs/guide.md`](docs/guide.md) and [`docs/developer.md`](docs/developer.md) for details (Chinese).

Use it only on devices and apps you own or are authorized to automate. Licensed under the [MIT License](LICENSE).
