# 开源选型（优先用成熟开源，少造轮子）

> 原则：能直接用成熟开源/官方组件的不自研；优先 **Apache-2.0 / MIT / BSD** 等可商用宽松许可，避开 GPL/AGPL 与附加「非商业」限制（除非只做独立进程/工具调用且经法务确认）。每个引入项记录版本、许可、来源，发布物附 `THIRD_PARTY_LICENSES`。

| 模块 | 选用 | 许可 | 理由 / 替代与避坑 |
|---|---|---|---|
| 画面流（Android） | **scrcpy-server**（已在用） | Apache-2.0 | `raw_stream` 纯 H.264 + `KEY_REPEAT_PREVIOUS_FRAME_AFTER` 解决静态/尾帧；省去自研 MediaCodec 采集协议。不采用旧 minicap（Android 高版本兼容差） |
| 画面流（iOS） | **WebDriverAgent (WDA)** + 自建 MJPEG 读取（已在用） | BSD-3（WDA）/ MIT（iPhone-use） | 成熟、已有真机验证；不重写 WDA |
| 浏览器/中控解码 | H.264 直推 + **WebCodecs / MSE**（M18 起替换 MJPEG 重编码路径）；参考 **ws-scrcpy / QtScrcpy** | Apache-2.0 | 降低 ffmpeg 转码 CPU；中控台后续按需用 WebCodecs 播放 scrcpy H.264；QtScrcpy 的群控同步交互作参考 |
| 设备农场/中控管理 | 参考 **DeviceFarmer STF** 架构（Apache-2.0） | Apache-2.0 | 借鉴设备分组/预约/远程控制/批量文件/审计；不直接套其 minicap 老栈 |
| JS 运行时（Android APK + IDEA 插件/USB 版主机侧） | **Mozilla Rhino** | MPL-2.0 | 纯 JVM、天然直通 Java 类库/对象（对齐传统自动化引擎「JS 可用 Java 类库」），同一引擎复用在 Android 与 IntelliJ 插件；QuickJS 可后续作轻量备选 |
| JS 运行时（iOS 脱机 IPA） | **JavaScriptCore**（系统框架） | 系统自带 | 原生、体积小、Swift/ObjC 桥成熟；与统一 JS API 层配合 |
| JS API 兼容 | 自研统一 API 层 + **JS 兼容别名层** + `.d.ts` 类型 | 自研 | 不复制第三方工具代码；仅做语义/命名兼容适配 |
| Android 无障碍/节点/自动化核心 | 自研 Kotlin（官方 `AccessibilityService` API）+ 参考 **uiautomator2 / Appium UiAutomator2**（Apache-2.0/MIT） | 自研 + Apache-2.0 参考 | **AutoX.js 为 GPL-2.0 + 原 Auto.js 非商业条款，不能作为商业产品代码基**，只作功能清单参考；adb 路径可复用 uiautomator2（MIT）作回退 |
| Android JS 脚本 IDE | **IntelliJ Platform Gradle Plugin**（官方）+ 语言服务/LSP | Apache-2.0 | 官方推荐构建方式；不手写 JS 解析器/补全 |
| 代码编辑器（Web/H5 设计器） | **Monaco Editor** | MIT | VSCode 同款编辑体验、TS 类型提示 |
| H5 UI 设计器 | **GrapesJS** | BSD-3-Clause | 成熟 HTML/CSS 可视化搭建器，扩展自定义 block 绑定脚本事件；不自研画布引擎 |
| OCR | **RapidOCR**（Apache-2.0）+ **PP-OCRv5 ONNX 模型**（Apache-2.0）+ ONNX Runtime（MIT） | Apache-2.0 / MIT | 现成的 PP-OCRv5 ONNX 预处理/后处理/字典封装，我们只包 HTTP 服务与 ROI/批量；比手写 det/rec 管道快 |
| 目标检测 | **YOLOX**（Apache-2.0）或 **PaddleDetection PP-YOLOE**（Apache-2.0）→ ONNX Runtime | Apache-2.0 | 避开 Ultralytics AGPL-3.0（闭源商用需买商业许可）；训练/导出脚本清晰 |
| 传统图像 | **OpenCV** | Apache-2.0 | 找图/找色/特征/多尺度；已有使用 |
| iPhone CoreDevice（免 Xcode） | **pymobiledevice3**（随 macOS 客户端内置）
| GPL-3.0-or-later（如实登记；2026-12-28 决定暂不计许可，后续闭源商用需复核/改为可选下载） | 官方支持 macOS/Win/Linux（iOS 17.4+ 隧道三平台一致），是免 Xcode 的 iPhone 路线首选；`phonectl pmd3` 代理其 CLI |
| iOS WDA 路线 | **iPhone-use**（MIT，随包内置精简 `third_party/iphone-use/`）+ **WebDriverAgent**（BSD-3） | MIT / BSD-3 | WDA 首次构建/签名仍需本机 Xcode；不装 Xcode 走 CoreDevice |
| iOS BLE HID 校准参考 | **ghbhiee/iphone-hil** | MIT | AssistiveTouch 指针加速度/pacer 校准参考；固件仍用 ESP-IDF |
| HID 固件 | **ESP-IDF + TinyUSB**（MIT，USB/OTG HID）；**NimBLE + Espressif HID 例程**（Apache-2.0，BLE HID 键盘/鼠标） | MIT / Apache-2.0 | 官方组件成熟，别自己写 USB/HID 协议栈 |
| Web 自动化 | **Playwright** | Apache-2.0 | 浏览器/WebView 驱动成熟；接统一 Driver 接口 |
| 云控权限/账号 | **Casdoor**（Apache-2.0）+ **Casbin**（Apache-2.0） | Apache-2.0 | 多租户 SSO/RBAC 现成；不自研账号体系 |
| 任务队列/网关 | FastAPI（现有）+ PostgreSQL + Redis/Celery 或 NATS JetStream | BSD/Apache-2.0 | 先简单可运维；设备长连接仍走 ASGI WebSocket 集群 |
| OpenAPI/SDK | FastAPI 原生 `/openapi.json` + **openapi-generator** / **openapi-typescript** | Apache-2.0/MIT | 自动生成 Python/TS/Java SDK，避免手写漂移 |
| 授权/license | 自研 Ed25519 离线 license + 在线激活表（量小） | 自研 | 不依赖商业授权 SaaS；后续可接支付/发票系统 |
| 打包/安装 | **PyInstaller**（边车 onedir）+ **Electron 40**（窗口壳，electron-builder 打包，macOS dmg / Windows zip / Linux AppImage）+ Android Gradle 变体 | GPL-2.0-or-later（bootloader 例外）/ MIT | 三平台同一套 Chromium；壳只当浏览器，界面仍是本地 `phonectl serve` 托管的 `web/` 设备墙 |

## 明确不采用（许可证或技术原因）

- **PyInstaller（GPL-2.0-or-later + bootloader 例外）**：仅用于 `build_app.py --standalone` 生成独立运行时；bootloader 例外允许打包闭源应用，发布时随包附带其 COPYING.txt 并在 `THIRD_PARTY_LICENSES` 登记；不装进运行时依赖（`[desktop]` optional）。
- **AutoX.js / Auto.js**：GPL-2.0 且继承原 Auto.js「MPL-2.0 + 非商业性使用」条款，商业闭源产品不能复用其代码；只参考功能。
- **Ultralytics YOLO（AGPL-3.0）**：闭源分发需商业授权，默认不用；选 YOLOX / PP-YOLOE。
- **pymobiledevice3（GPL-3.0）**：不随闭源安装包分发；用 MIT 的 go-ios + 自研/系统工具。
- **screenrecord 作为 Android 主视频源**：VFR/尾帧问题已实测，保留为回退后端（`PHONECTL_ANDROID_STREAM_BACKEND=screenrecord`）。
- **自研 OCR det/rec 预处理、自研 JS 解析器、自研 H5 画布、自研 USB HID 栈、自研账号/RBAC**：均有成熟开源替代。

## 版本与合规流程

1. 新依赖先在 `docs/oss-choices.md` 登记（名称/版本/许可/来源/商用判断）。
2. 生成/维护 `THIRD_PARTY_LICENSES.md`（notices、LICENSE 文本，见仓库根 `THIRD_PARTY_LICENSES.md`）；发布包附带——
   macOS 客户端把本文件与 adb `NOTICE.txt`、ffmpeg `COPYING.LGPLv2.1`、scrcpy README 拷进
   `PhoneCtl.app/Contents/Resources/licenses/`（`packaging/desktop/build_app.py::copy_licenses()`，`tests/test_licenses.py` 校验）。
3. GPL/AGPL/非商业限制依赖默认 **deny**，需明确评审记录。
4. 每季度检查安全公告并升级；锁定可复现版本（`uv.lock`/Gradle version catalog/pnpm lock）。

## Agent 会话页运行时

| 模块 | 选用 | 许可 | 理由 / 限制 |
|---|---|---|---|
| Agent 对话页面 + 会话运行时 | **DeepSeek Harness** `@deepseek-ai/dsh@0.4.0-alpha.1`（上游 commit `e018ed8b`，`third_party/dsh`） | MIT | 复用其 Web 会话/工具卡/审批/会话持久化，用 profile patch 裁剪成「phone-ctl 手机控制模式」（只暴露 `mcp__phone-ctl__*` 工具、关遥测、固定 workspace、隐藏编码面板）。**未修改上游源码**；以独立 Node 进程/sidecar 运行，不打包进 phone-ctl Python wheel。版本 pin 死，升级按 `third_party/dsh/UPSTREAM.md` 回归。 |
| dsh 的两个关闭项 | `session-log-deepseek`、`product-analytics`/`desktop-product-telemetry` | — | 默认会把会话日志/产品埋点外传；patch 中强制关闭（`profiles/agent-web/phone-ctl.patch.yml.tpl`），上线门禁。 |

| ffmpeg（Windows 内置） | **BtbN/FFmpeg-Builds** `win64-lgpl` 静态 zip（钉死 `autobuild-2026-12-27-12-42` tag，只取 `ffmpeg.exe` + `LICENSE.txt`） | LGPL-2.1-or-later | BtbN 官方提供 Windows LGPL 构建（macOS 没有官方 LGPL 预编译才自建）；sha256 入 `bins.lock.json` |
