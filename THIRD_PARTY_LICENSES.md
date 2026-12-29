# 第三方组件与许可（THIRD_PARTY_LICENSES）

随 `PhoneCtl.app` 分发的第三方二进制/组件清单。内嵌二进制定义见 `packaging/desktop/bins.lock.json`，
下载与校验脚本 `packaging/desktop/fetch_bins.py`（`third_party/bin/` 不入 git，构建时按锁文件获取）。

**随包位置**：`PhoneCtl.app/Contents/Resources/licenses/`（由 `packaging/desktop/build_app.py::copy_licenses()` 拷入）：
本文件 `THIRD_PARTY_LICENSES.md`、adb 的 `NOTICE.txt`、ffmpeg 的 `COPYING.LGPLv2.1`、`scrcpy-server-README.md`。
LGPL 组件（ffmpeg）的**源码获取**：发布版本源码 tarball `https://ffmpeg.org/releases/ffmpeg-7.1.tar.xz`，
可用本仓库 `tools/build-ffmpeg-macos.sh` 复现同样配置的构建（`--disable-gpl --disable-nonfree`，仅 h264 解码 + mjpeg 编码）。

## 随安装包内置的二进制

| 组件 | 版本 | 许可 | 来源 | 随包附带文件 |
|---|---|---|---|---|
| **adb**（Android SDK Platform-Tools） | 37.0.4 | Apache-2.0 | `https://developer.android.com/tools/releases/platform-tools`（`platform-tools_r37.0.4-darwin.zip`，sha256 `afc79bd6…`） | `licenses/NOTICE.txt`（`third_party/bin/<platform>/NOTICE.txt`） |
| **ffmpeg** | 7.1（自建 LGPL 最小构建） | LGPL-2.1-or-later（configure `--disable-gpl --disable-nonfree`） | 源码 `https://ffmpeg.org/releases/ffmpeg-7.1.tar.xz`（sha256 `40973d44…`）；构建脚本 `tools/build-ffmpeg-macos.sh` | `licenses/COPYING.LGPLv2.1`（源码副本见 `third_party/bin/<platform>/`） |
| **scrcpy-server** | v5.1 | Apache-2.0 | `https://github.com/Genymobile/scrcpy/releases/tag/v5.1`（sha256 `7adb82c9…`，见 `third_party/scrcpy/README.md`） | 本文件 + scrcpy 仓库 LICENSE |
| **Node.js**（host-js Node 桥 / Agent 会话页 dsh 运行时；dsh engines 要求 `^24.22.3`） | 24.22.3 | MIT（含第三方依赖声明，见 LICENSE） | `https://nodejs.org/dist/v24.22.3/node-v24.22.3-darwin-arm64.tar.gz`（sha256 `ff6e17d4…`，只取 `bin/node`） | `licenses/LICENSE.node.txt`（`third_party/bin/<platform>/LICENSE.node.txt`） |
| **DeepSeek Harness（dsh，Agent 会话页运行时）** | 0.4.0-alpha.1（npm `@deepseek-ai/dsh` 及其依赖，含 fork 客户端插件 `@deepseek-ai/dsh-client-ui-phone-ctl`） | MIT | `https://github.com/deepseek-ai/deepseek-harness`（`packaging/desktop/agent.lock.json` 锁版本，`prepare_agent.py` 安装） | `licenses/DeepSeek-Harness-LICENSE.txt`；随包在 `Contents/Resources/agent/dsh/` |
| **adb（Windows）**（Android SDK Platform-Tools win 包） | 37.0.4 | Apache-2.0 | `https://dl.google.com/android/repository/platform-tools_r37.0.4-win.zip`（sha256 `03970b47…`，见 `bins.lock.json`） | `licenses/NOTICE.txt`；随包 `adb.exe` + `AdbWinApi.dll` + `AdbWinUsbApi.dll`（Windows 绿色 zip） |
| **ffmpeg（Windows，BtbN win64 LGPL 静态构建）** | 8.1.4-49-gaa9f7a5289（`autobuild-2026-12-27-12-42`） | LGPL-2.1-or-later | `https://github.com/BtbN/FFmpeg-Builds/releases/tag/autobuild-2026-12-27-12-42`（sha256 `ae34a86f…`，见 `bins.lock.json`） | `licenses/LICENSE.ffmpeg.txt`；随包只取 `ffmpeg.exe` |
| **Node.js（Windows）** | 22.19.0 win-x64 | MIT | `https://nodejs.org/dist/v22.19.0/node-v22.19.0-win-x64.zip`（sha256 `ea3fad0e…`，见 `bins.lock.json`） | `licenses/LICENSE.node.txt`；随包只取 `node.exe` |
| **PyInstaller bootloader**（打进 `.app` 的运行时引导） | 6.x | GPL-2.0-or-later **附 bootloader 例外条款**（允许打包闭源程序） | `https://pyinstaller.org` | 构建时随 PyInstaller 发行物附带 `COPYING.txt`（位于打包环境的 PyInstaller 发行包内；不随 `.app` 复制） |
| **Electron**（桌面窗口壳，内含 Chromium / Node.js） | 40.10.2 | MIT；Chromium 为 BSD-3-Clause 等第三方组合许可 | `https://www.electronjs.org`（npm `electron@40.10.2`） | `Contents/Resources/LICENSE.electron.txt`、`Contents/Resources/LICENSES.chromium.html`（electron-builder 自动附带；`packaging/desktop/electron/package.json` 锁版本） |
| **pymobiledevice3**（iPhone CoreDevice 驱动，随边车内置） | 11.83.0 | **GPL-3.0-or-later**（如实登记；以独立子进程方式调用；再分发/商用请自行评估 GPL 义务，或改为不内置、由用户单独安装） | `https://github.com/doronz88/pymobiledevice3` | 本文件（源码随 Python 运行时打包，`phonectl pmd3` 代理执行） |
| **iPhone-use**（WDA MCP server，纯 Python 精简副本 `third_party/iphone-use/`） | 0.3.12 | MIT | 上游 [zhongerxin/iPhone-use](https://github.com/zhongerxin/iPhone-use)（MIT，见其 LICENSE） | `licenses/iphone-use-LICENSE.txt`；WDA 仍需本机 Xcode |
| **RapidOCR + PP-OCR ONNX 模型 + ONNX Runtime**（内置视觉服务 OCR） | rapidocr 3.10.1 / onnxruntime 1.32.0 | Apache-2.0 / MIT | `https://github.com/RapidAI/RapidOCR`、`https://onnxruntime.ai` | 模型与运行库随 Python 运行时打包（`--collect-all rapidocr onnxruntime`） |
| **YOLOX-Tiny ONNX**（内置视觉服务检测模型 `assets/bin/models/yolox_tiny.onnx`） | 0.1.1rc0 | Apache-2.0 | `https://github.com/Megvii-BaseDetection/YOLOX/releases/tag/0.1.1rc0`（sha256 `427cc366…`，见 `bins.lock.json`） | 本文件 + 模型文件随包 |

ffmpeg 只用到的组件：`h264` 解码器、`mjpeg` 编码器、`mpegvideo` 系列、`scale`/`format` 滤镜、`pipe` 协议、`h264` 解复用器。

## 运行时内含的 Python 包（PyInstaller 收集）

`uvicorn`、`starlette`、`sse_starlette`、`websockets`、`apscheduler`、`mcp`、`fastapi`、`pydantic`、`httpx`、`pillow`、
`pyobjc`（仅 macOS：`Vision` / `Quartz` / `Foundation` / `AppKit`）等，均为 MIT / BSD / Apache-2.0 许可；
各自许可文本位于其发行包内（`*.dist-info/LICENSE*`）。

## 仓库内已定的开源选型（未打包或随代码分发）

| 组件 | 许可 | 用途 | 记录位置 |
|---|---|---|---|
| GrapesJS | BSD-3-Clause | H5 UI 设计器（`web/vendor/grapesjs/`，含 `LICENSE`） | `docs/oss-choices.md` |
| RapidOCR + PP-OCR ONNX 模型 | Apache-2.0 | 视觉服务 OCR（`services/vision/`） | `docs/oss-choices.md` |
| YOLOX（YOLOX-Tiny ONNX） | Apache-2.0 | 视觉服务检测 | `docs/oss-choices.md` |
| OpenCV | Apache-2.0 | 找图/找色/TemplatePerceiver（`opencv-python` 依赖，随 Python 运行时收集；未随 macOS 客户端包强制内置） | `docs/oss-choices.md` |
| Rhino | MPL-2.0 | Android Agent 端 JS 引擎 | `docs/oss-choices.md` |
| go-ios | MIT | iOS 设备管理参考（未内置） | `docs/oss-choices.md` |
| DeepSeek Harness (dsh) fork | MIT | Agent 会话页（`third_party/dsh/`，按上游 MIT 保留声明） | `third_party/dsh/UPSTREAM.md` |

## 不再分发的构建（重要）

- **evermeet.cx 的 macOS ffmpeg 构建**：带 `--enable-nonfree`（含 faac），**不可再分发**，不得打进安装包。
- 任何 GPL/AGPL 组件（如 Ultralytics YOLO、AutoX.js）**禁止**进入本仓库或安装包。
