# 桌面客户端（PhoneCtl.app，Electron 窗口壳 + Python 边车）

PhoneCtl 的桌面形态是**强客户端**：一个 `.app` 里包含 **Electron 窗口壳**（主进程 `main.js`）+ **PyInstaller Python 边车**（`phonectl` CLI + 控制面 `serve` + MCP + 驱动 + 感知链 + `web/` 设备墙 + `runtime/js/` + 内置 **adb / ffmpeg / scrcpy-server** + 本地 SQLite）。用户双击即用：**独立窗口**打开设备墙（不再跳到系统浏览器），零安装、不依赖仓库 `.venv`、不依赖云服务器。

云端只保留轻服务（授权签发、release manifest、脚本市场），不参与设备控制。

## 1. 用户怎么装、怎么用

1. 拿到 `PhoneCtl-<版本>.dmg` → 把 `PhoneCtl.app` 拖到「应用程序」。
2. **首次打开用「右键 → 打开」**（未做 Apple 公证，直接双击会被 Gatekeeper 拦一次）；系统仍拦截时执行
   `xattr -dr com.apple.quarantine /Applications/PhoneCtl.app`。dmg 根目录附 `README.txt`（首次打开说明），内容同此。
3. 双击打开：Electron 起窗口（Dock 里是 PhoneCtl 图标、标题 PhoneCtl、无地址栏）→ 主进程自动做环境自检（幂等 `setup`）→ 后台起边车 `phonectl serve`（`127.0.0.1:8840`）→ 等 `/health` → 窗口载入 `http://127.0.0.1:8840/?token=<token>` 设备墙。
4. 再双击一次（或点 Dock 图标）：单实例锁生效 → 唤醒已有窗口，不会起第二个控制面/第二个窗口。
   - 若控制面已在运行（比如你手动 `phonectl serve` 起的）：直接复用，沿用已有实例（此时关窗口不会停你手动起的那个）。
5. 关窗口 / ⌘Q：**退出即停边车**（只停自己起的那个），下次双击会重新拉起；端口 8840 不会残留监听。
6. 菜单栏：`PhoneCtl`（打开 Agent 会话 / 关于 / AI 设置 / 在浏览器打开 / 隐藏 / 退出；「新建 Web 自动化窗口」默认隐藏，`PHONECTL_ELECTRON_WEB_WINDOW=1` 才出现）、`编辑`（复制粘贴）、`视图`（重新加载 ⌘R、缩放、全屏、DevTools）、`窗口`。
7. 设备墙右上角「⋯」：环境自检横幅、**AI 设置**（`~/Library/Application Support/phone-ctl/llm.json`，0600，不回显明文）、**关于**（版本/数据目录、检查更新/下载更新/安装并重启）。
8. 网页里触发的下载（截图 PNG、导出文件）走 Electron `will-download`，**直接保存到「下载」目录**（重名自动加 ` (1)`）；外链（http/https）用系统浏览器打开，窗口内不会跳走。
9. 数据目录：`~/Library/Application Support/phone-ctl`（token、`llm.json`、`desktop-serve.log`、`desktop-launch.log`、`desktop-update.log`、数据库、runs）——与 CLI 完全共用。
10. **冻结态不再扫描桌面**：`iphone_use_dir` 用包内 `iphone-use/`、`app_repo` 落数据目录，都不再默认指向仓库工作副本（消除启动时的磁盘访问 TCC 弹窗）；只有显式 `IPHONE_USE_DIR` / `PHONECTL_APP_REPO` 才用外部路径。系统权限只剩真正用到时的「屏幕录制 / 辅助功能」（PC 驱动）与 USB 配对授权。

## 2. 内置组件

| 组件 | 来源 / 校验 | 说明 |
|---|---|---|
| Electron 40.10.2（MIT） | `packaging/desktop/electron/package.json` 锁版本；`npm install`（可 `ELECTRON_MIRROR` 换源） | 窗口壳：单实例锁、菜单、`will-download`、外链处理、退出杀边车；三平台同一套 Chromium |
| Python 边车（PyInstaller onedir） | `build_app.build_pyinstaller_runtime()` 打 `phonectl`；`--add-data` 带 `web/`、`runtime/js/`、`profiles/`、`templates/`、内置二进制、许可 | 控制面 + 驱动 + OCR + MCP，位于 `Contents/Resources/bin/phonectl`；随包默认流程/模板在冻结态首次运行铺到数据目录（不覆盖已有） |
| `adb`（platform-tools 37.0.4，Apache-2.0） | `packaging/desktop/bins.lock.json` 锁 sha256；`fetch_bins.py --fetch` 构建期获取 | 用户机器没装 Android SDK 也能认机/截图/输入 |
| `ffmpeg`（7.1，**自建 LGPL 最小构建**） | `tools/build-ffmpeg-macos.sh`（`--disable-gpl --disable-nonfree`，只留 h264 解码 + mjpeg 编码） | 投屏流解码 → MJPEG；evermeet.cx 的构建带 `--enable-nonfree` 不可再分发，不用 |
| `scrcpy-server` v5.1（Apache-2.0） | `third_party/scrcpy/`（sha256 校验） | Android 画面流 |
| **Node.js 22.19.0**（MIT） | `bins.lock.json` 锁 sha256；`fetch_bins.py --fetch` 从 nodejs.org 官方 tar.gz 只取 `bin/node` + LICENSE（~110MB） | `host-js`（Node 桥）与 Agent 会话页（dsh）；`bins.ensure_bundled_path()` 把 `assets/bin` 放 PATH 最前，用户机器不需要装 Node |
| **pymobiledevice3 11.83.0**（GPL-3.0，见 `THIRD_PARTY_LICENSES.md`） | 打进 Python 边车（`--collect-submodules/--collect-data pymobiledevice3` + 全量 dist-info 元数据） | **iPhone CoreDevice 路线（免 Xcode）**：`phonectl pmd3 -- <args>` 代理其 CLI（冻结态用 `runpy` 跑 `pymobiledevice3.__main__`）；设备自检里有 `coredevice` 项 |
| **iPhone-use 0.3.12**（MIT，精简副本 `third_party/iphone-use/`） | `--add-data` 成 `_internal/iphone-use/`；只含 `server/`（零依赖纯 Python MCP）+ 元数据，不含 assets/tests | WDA 路线用；冻结态由 `phonectl run-py <server/iphone_use.py>` 用内置 Python 运行。**WDA 首次编译/签名仍需本机 Xcode**（App Store 引导；不装 Xcode 用 CoreDevice） |
| **内置视觉服务**：RapidOCR 3.10.1 + PP-OCR ONNX 模型 + ONNX Runtime 1.32 + YOLOX-Tiny ONNX | Python 边车（`--collect-all rapidocr onnxruntime`；模型 `assets/bin/models/yolox_tiny.onnx`，`bins.lock.json` 锁 sha256） | `phonectl serve` 启动时在本进程线程自启 `127.0.0.1:8850`（`phonectl/embedded_vision.py`），并把 `PHONECTL_VISION_URL` 指向它 → `/vision/ocr` `/vision/find_image` `/vision/find_color` `/vision/detect` 全可用；**懒加载**（首次 OCR ~7s，之后百毫秒级）；`PHONECTL_EMBED_VISION=0` 可关，或显式 `PHONECTL_VISION_URL` 走外部服务 |
| **Web 自动化浏览器**（开发/Web 测试用，默认菜单隐藏） | 复用 **Electron 自带 Chromium**：`main.js` 开 `--remote-debugging-port`（默认 9333，`PHONECTL_ELECTRON_CDP_PORT` 可改）并把 `PHONECTL_WEB_CDP_URL` 传给边车；`PHONECTL_ELECTRON_WEB_WINDOW=1` 启动时才显示菜单「PhoneCtl → 新建 Web 自动化窗口」，打开一个被 CDP 驱动的 `about:blank` 窗口 | 设备列表里出现 `web-<id>`（驱动过滤掉 app 自己的窗口：设备墙 `127.0.0.1:<HTTP_PORT>`、Agent 会话 `127.0.0.1:<PHONECTL_AGENT_PORT=8830>`（含 localhost）、`devtools://`、`chrome://`）；不走菜单时日常界面不出现空白窗口；用户机器不需要装 Chrome |
| 许可文本 | `copy_licenses()` → `Contents/Resources/licenses/` | `THIRD_PARTY_LICENSES.md`、`NOTICE.txt`（adb）、`COPYING.LGPLv2.1`（ffmpeg）、`LICENSE.node.txt`（Node）、`scrcpy-server-README.md`；Electron 自带 `LICENSE.electron.txt`、`LICENSES.chromium.html` 在 Resources 根 |

`third_party/bin/` 与 `packaging/desktop/electron/node_modules/` 不入 git（二进制/依赖）；前者按锁文件获取，后者 `npm install`。缺件或 sha256 不符时构建直接失败。

## 3. 客户端命令面（`phonectl client ...`）

Electron 壳里的边车就是同一个 CLI（路径 `Contents/Resources/bin/phonectl`；旧原生壳是 `Contents/Resources/runtime/phonectl`）：

```bash
APP=/Applications/PhoneCtl.app/Contents/Resources/bin/phonectl
$APP client doctor                 # 环境自检（python/数据目录/adb/ffmpeg/scrcpy/ios/WDA/vision/内置资源/运行模式）
$APP client status                 # 版本、运行模式（打包/源码）、更新、AI 设置、自检
$APP client open --no-browser      # 打印带 token 的设备墙 URL（token 打码）
$APP client stop / restart / logs  # 停/重启控制面；看 desktop-serve.log 尾部
$APP client update --check | --download | --apply
$APP client install-deps --only adb,ffmpeg [--yes]   # 仅源码模式需要（打包版已内置）
```

- 命令行不经过 Electron：直接调边车即可；`client launch`（原生壳路径）仍可用（会开浏览器）。
- 启动逻辑：Electron `main.js` 负责起边车/等健康/开窗/退出清理（`PHONECTL_HTTP_PORT`、`PHONECTL_DATA`、`PHONECTL_ELECTRON_NO_WINDOW=1` 隐藏窗口、`PHONECTL_ELECTRON_HEALTH_WAIT_MS` 等健康超时）；原生壳（`--native`）走 `phonectl/client_launcher.py`（`.launch.lock` 并发互斥 + `desktop-launch.log`，shell 只 `exec "$BIN" client launch`）。
- 退出码：`status` 恒 0；`doctor` 必需项失败 1；`stop` 无进程 1；`restart` 超时 1；`update --check` 无 manifest 2、下载校验失败 1、源码模式 `--apply` 2。

## 4. 环境自检（`doctor` / `GET /client/status`）

同一份实现（`phonectl/doctor.py::collect_checks`）供 `phonectl setup --check`、`client doctor`、HTTP 共用：

- 必需项：`python`（≥3.10）、`data_dir_writable`。
- 内置优先：`android_adb`、`ffmpeg`、`node`、`coredevice`（pymobiledevice3）、`iphone_use`、`vision`（内置时显示「内置 RapidOCR + YOLOX（serve 自启 …）」）——detail 均标注「内置 …」；`scrcpy_server`（`locate_server_file`，不触发下载）、`bundled_assets`（frozen 下 `_MEIPASS/web/index.html`）。
- 平台相关：`ios_xcrun` / `xcodebuild`（提示「App Store 装 Xcode；只有 iPhone 走 WDA 才需要，CoreDevice 不需要」）/ `iphone_use` / `wda`（非 macOS 返回 `supported=false`，UI 显示灰色「不支持」）、`web_cdp`（Electron 壳自带 CDP 时 probe `/json/version`）、`vision`（外部 URL 才探测；否则看内置开关）。
- `client_mode`：`打包运行时 vX.Y.Z` / `源码/仓库模式 vX.Y.Z`。
- Web 顶部横幅 `#clientBanner` 只展示缺项（带 hint 与「重新检测」「不再提示」，偏好存 `localStorage.phonectl_hide_env_banner`）；全绿时一行也不显示。

HTTP（仅 master token，租户 key 403 `master_only`）：`GET /client/status`、`GET/PUT /client/llm`、`GET /client/update`、`POST /client/update/download|apply`。

## 5. 更新（检查 / 下载 / 安装）

- 更新源：环境变量 `PHONECTL_UPDATE_MANIFEST` 指向 `release-manifest.json`（本地路径 / `file://` / `http(s)://`，≤256KB；字段见 `docs/release.md`）。
- `GET /client/update` / `phonectl client update --check`：比对版本，返回 `available/latest/notes/artifact{url,sha256,size}`（不下载）。
- 下载：`POST /client/update/download`（存 `<data_root>/updates/`）或 `phonectl client update --download [--out DIR]`；先写 `.<name>.part`，**大小和 sha256 都对**才 `os.replace` 成正式文件，失败删临时文件；http 断流按 `retries` 重试。
- 安装（仅 macOS，且仅打包运行时；源码模式拒绝）：
  1. `hdiutil attach` 挂到临时目录；
  2. 校验新包：`codesign --verify --deep --strict` 必须过；`Identifier` 与当前 app 一致（`com.phonectl.desktop`）；两边都有 Team ID 时必须相同；ad-hoc/未签名两边 Team 都为空 → 只告警「跳过 Team 校验」；
  3. 生成 `$DATA_DIR/handoff-update.sh`：等旧 pid 退出 → `mv` 旧 app 到 `.old` → `ditto` 新 app 到 `/Applications`（不可写改 `~/Applications`）→ 失败回滚 → `xattr -dr com.apple.quarantine` → 删 `.old` → `hdiutil detach` → `open` 新 app；
  4. 独立进程执行脚本（`/bin/sh`），当前进程退出（Web 点「安装并重启」= 交接脚本等 serve 的 pid，serve 收到 SIGTERM 后脚本继续；Electron 侧边车退出后随之退出）。
  任何前置校验失败都**不动已装应用**并 detach，返回错误码（`attach_failed / no_app_in_dmg / signature_invalid / identifier_mismatch / team_mismatch / target_not_writable`）。
- Electron 壳与原生壳都是普通 `.app` 包，交接脚本只做 `ditto + xattr + open`，两种壳都适用（**跨壳替换未实测**，原生壳→Electron 壳建议直接重装 dmg）。
- 限制（如实）：增量/差分更新、灰度发布未做；`services/*` 不在客户端包内；Windows 绿色 zip 的打包链与自替换脚本已就绪并单测（`scripts/build-win.ps1`、`release.sh --win-zip`），但需在 Windows x64 上出包并真机验收（见 `docs/release.md` §8）。

## 6. 构建与打包

构建前安装桌面打包依赖（PyInstaller + 内置 iPhone CoreDevice 需要的 pymobiledevice3）：

```bash
.venv/bin/pip install -e ".[dev,desktop]"
```

# 强客户端一键发布（默认 Electron 窗口壳）：PyInstaller 边车 → electron-builder → codesign → dmg → client-smoke + electron-smoke
bash scripts/release.sh --client --notes "PhoneCtl 内测"

# 只构建 Electron 壳的 .app / dmg：
cd packaging/desktop/electron && npm install     # 首次（需 Node 18+；国内可 export ELECTRON_MIRROR=https://npmmirror.com/mirrors/electron/）
cd ../../..
.venv/bin/python packaging/desktop/fetch_bins.py --fetch        # 拉 adb/ffmpeg（校验 sha256）
.venv/bin/python packaging/desktop/make_icon.py                 # 重新生成 AppIcon.{icns,ico,png}（可选）
.venv/bin/python packaging/desktop/build_electron.py --out dist --version 0.1.0 --keep-app --no-dmg
# 复用已打好的 PyInstaller 运行时（省 1–3 分钟；里面是当时那份代码，发版别用旧目录）：
.venv/bin/python packaging/desktop/build_electron.py --out dist --version 0.1.0 --runtime-dir dist/_runtime/phonectl

# 旧原生壳（启动器 + 浏览器）仍可构建/发布：
bash scripts/release.sh --client --native --notes "旧壳"
```

`build_electron.py` 步骤：
1. **边车**：无 `--runtime-dir` 时调 `build_pyinstaller_runtime()`（PyInstaller `--onedir` + `--add-data web/runtime/js/profiles/templates/iphone-use/assets-bin/assets-scrcpy/licenses`；`--collect-all rapidocr onnxruntime`、`--collect-submodules/--collect-data pymobiledevice3`、全量 `--copy-metadata`（`apple_compress` 等要查元数据）、`--exclude-module torch/onnx/jedi/psycopg` 避免训练依赖混进来），落到 staging `sidecar/`。
2. **npm 依赖**：`packaging/desktop/electron/node_modules` 缺 electron/electron-builder 时自动 `npm install`（`--no-npm` 关闭，缺则失败）。
3. **electron-builder `--mac dir`**（`identity: null`，跳过它的自动签名）→ `out/mac-arm64/PhoneCtl.app`；`extraResources` 把 `sidecar/` 拷成 `Contents/Resources/bin/`；`package.json` 的 `version` 由 `--version` 写入。
4. **licenses** → `Contents/Resources/licenses/`；**codesign** `--force --deep --sign "<identity>"`（默认 `-` ad-hoc）+ `--verify --deep --strict`。
5. **dmg**：复用原生壳的 `build_dmg()`（staging 加 `README.txt` 首次打开说明 + `Applications` 软链，`hdiutil create -format UDZO`）。

产物结构：

```
PhoneCtl.app/Contents/MacOS/PhoneCtl          # Electron 主进程
PhoneCtl.app/Contents/Resources/app.asar      # main.js / preload.js / package.json
PhoneCtl.app/Contents/Resources/bin/phonectl  # 边车（含 _internal/web、assets/bin/adb|ffmpeg、assets/scrcpy、licenses）
PhoneCtl.app/Contents/Resources/licenses/     # THIRD_PARTY_LICENSES.md / NOTICE.txt / COPYING.LGPLv2.1 / scrcpy README
PhoneCtl.app/Contents/Resources/icon.icns     # 图标（electron-builder 改名）
PhoneCtl-<版本>.dmg                            # 根目录 README.txt + Applications 软链 + PhoneCtl.app
```

- 体积（实测）：Electron 壳 `.app` ≈ 714MB（其中边车 ~439MB：内置 adb/ffmpeg/node/scrcpy + pymobiledevice3 + RapidOCR/ONNX Runtime/YOLOX + iPhone-use），dmg ≈ 350MB（原生壳 dmg 曾为 107MB；多出来的是 Electron/Chromium 与全内置运行库）。
- 无人值守验收：
  - `tools/client-smoke.py --dmg <dmg> --json`（两种壳都认：`Resources/runtime/phonectl` 或 `Resources/bin/phonectl`）——挂 dmg + `cwd=/` + 干净数据目录 + `PATH=/usr/bin:/bin` → 起边车 `serve` → 验 `/health`、`/`、`/web/*`、`/devices` 401/200、`/client/status` 内置二进制与「打包运行时」。
  - `tools/electron-smoke.py --dmg <dmg> --json`——额外验 Electron bundle 结构（`MacOS/PhoneCtl`、`app.asar`、`Resources/bin/phonectl`、licenses、`CFBundleIdentifier=com.phonectl.desktop`）、`codesign --verify`、边车 `client status/doctor`，并**真启动 app**（`PHONECTL_ELECTRON_NO_WINDOW=1` 隐藏窗口）验 `/health`/`/`/`/devices`/`/client/status`（frozen=true）与**退出后端口释放**（边车被带走）。`--no-launch` 可跳过启动。

## 7. 首次启动向导 `phonectl setup`（仍在，Electron 启动时也会调用）

```bash
phonectl setup --check --non-interactive   # 只检查，不写任何文件（与 doctor 同一份检查项）
phonectl setup --non-interactive           # 初始化数据目录 + token + setup.json（幂等）
```

- token 来源优先级 `--token` > `PHONECTL_TOKEN` > 已有 `<data_dir>/token` > 自动生成（文件 0600）。
- `setup.json` 只记录 version/时间/data_dir/vision_url/token_configured（不含 token 明文）。
- 原生壳双击时 `client launch` 会先跑 `setup --non-interactive`；Electron 源码模式由 `main.js` 起边车前跑（打包态边车 `serve` 自己会建目录/token）。

## 8. 签名与公证

```bash
# ad-hoc（默认；无证书，本地验 bundle 完整性，Gatekeeper 仍提示「未验证开发者」→ 右键打开）
python3 packaging/desktop/build_electron.py --out dist --version 0.1.0
# Developer ID 签名（拿到证书后）：build_electron / release.sh 传 --sign-identity "Developer ID Application: …"
bash scripts/release.sh --client --sign-identity "Developer ID Application: <Name> (<TEAM>)" --notes "…"
```

- `build_electron.py`：electron-builder 不签名（`identity: null`）→ 我们对 `.app` 跑 `codesign --force --deep --sign <identity>` + `--verify --deep --strict`（`--sign-identity ""` 跳过）。
- 原生壳（`--native`）仍走 `build_app.py` 的 `sign_app()` + `notarize()`（`xcrun notarytool submit --wait` → `stapler staple`）。
- **现状（如实）**：真实 Apple Developer ID 证书与公证**未做**（无账号/证书）；dmg 是 ad-hoc 签名（`codesign -dv`：`Identifier=com.phonectl.desktop`、`Signature=adhoc`、`TeamIdentifier=not set`），`spctl -a -vv` 返回 `rejected`，用户首次需右键打开。Electron 壳的公证还需要 `hardenedRuntime` + entitlements（electron-builder 支持 `mac.hardenedRuntime`/`entitlements`），**未验证**，所以 `release.sh --notarize` 对 Electron 壳显式拒绝（提示去掉 `--notarize` 或加 `--native`）；拿到证书后要单独补这一块并写验收记录（`spctl` accepted、`stapler validate`、另一台 Mac 双击不拦）。

## 9. 跨平台（Windows / Linux）

摘要：

- **已落地（代码 + 单测 + 本机可验证）**：`bins.lock.json` 的 `windows-x86_64` 资产（adb 37.0.4 win.zip 含 `adb.exe`+两个 DLL+NOTICE、ffmpeg **BtbN win64 LGPL 8.1.4-49-gaa9f7a5289** 钉死 autobuild tag 只取 `ffmpeg.exe`+`LICENSE.ffmpeg.txt`、node 22.19.0 win-x64、yolox 模型）已在本机 `fetch_bins --fetch --platform windows-x86_64` 实跑校验；`build_app.bundle_data_args(bin_plat=, sep=)` Windows `;` 分隔；`build_app.build_pyinstaller_runtime()` 兼容 Windows（`.venv/Scripts/pyinstaller.exe`、`phonectl.exe`、mac-only hidden-import 条件化）；`packaging/desktop/build_win.py`（PyInstaller 边车 → `copy_licenses(sidecar)` → `electron-builder --win zip --x64`）；`client_update.apply_update_win()` + `handoff-update.ps1`（等旧 pid → 关旧 PhoneCtl 壳 → Expand-Archive → robocopy /MIR → 失败回滚 → Start-Process）+ `apply_update_package()` 分派；`release_manifest.platform_key_for` 映射 `*-win-x64.zip → win32-amd64`；`main.js` `windowsHide: true`、`Scripts/python.exe`。
- **仍需真 Windows 机器（未验，别对客户承诺）**：Windows 上 PyInstaller 边车 + `electron-builder --win zip` 真出包、真机 adb/scrcpy/ffmpeg 流、PowerShell 更新脚本真跑、Authenticode 签名、SmartScreen、`tools/client-smoke.py` Windows 分支、Windows 上的 iPhone（CoreDevice / 预签名 WDA / HID 三路线）。

## 10. iPhone WDA 修复引导

连不上时不再只显示「WDA 不可达 / 需修复（WDA）」，而是给出**诊断 + 可执行步骤**：

- 后端 `phonectl/wda_guide.py:diagnose(cfg, device_id)`（纯函数、只读）：**按设备解析 state 目录**（`resolve_state_dir`：优先 `<data_root>/iphone-use-devices/<udid>/`，否则 `~/.local/share/iphone-use`；多 iPhone 各有独立 `config.json/local_port/jobs`），读其 `config.json` + `jobs/*.json` 最近任务（error / log_path 尾部）+ `GET <wda>/status` 探活（`PHONECTL_WDA_URL` 否则该设备 `local_port`）+ `which(xcodebuild/node/npm)`，分类为
  `ok / wda_starting / wda_unreachable / profile_untrusted / device_not_registered / xcode_missing / node_missing / not_configured / device_busy / phone_locked / unsupported`，
  （`device_not_registered`：设备未注册到开发团队 / Provisioning profile 不含该设备 → 引导走内置 CoreDevice 或让管理员注册 UDID，附「复制设备 UDID」按钮）；每类带 `title / detail / steps[] / actions[]`（如 `profile_untrusted`：解锁保持亮屏 → iPhone 设置→通用→VPN与设备管理 信任开发者证书 → 重试 → 过期点「重新构建并启动 WDA」或 `phonectl repair --rebuild` → 备选 CoreDevice 截图命令）。
  `last_job` 优先匹配设备 udid，匹配不到回退最近一条；`wda_url` 取 `PHONECTL_WDA_URL` 否则 `config.json.local_port`（默认 18110）。
- HTTP：`GET /devices/{id}/guide`（auth，只读，404 未知设备；带 `platform/state`）；`POST /devices/{id}/repair` 的响应在 iOS 设备上附带 `guide`（失败也能直接弹引导）。
- doctor：`wda` 检查失败时 `hint` 写入「点设备卡『WDA 修复引导』…（信任证书 / `phonectl repair --rebuild`）」，环境自检横幅直接显示可复制。
- 前端：`web/js/wda-guide.js` + `#wdaGuideDlg` 弹层（标题/说明/编号步骤/按钮：重试连接、重新构建并启动 WDA（约 1–3 分钟）、刷新诊断、复制命令；折叠区显示诊断码、探活、环境、最近任务错误与日志尾部）。设备卡 `needs_repair` 时画面下方出现「WDA 修复引导」按钮；卡片 ⋯ 菜单也有；「修复连接」失败自动弹引导（`retryDevice` 用响应里的 `guide`）。
- **多 iPhone + CoreDevice 兜底（2026-12-28 修）**：第二台 iPhone「设备 B 的 iPhone」（00008030-002F6A7B8C9D002E，iOS 26.2.1）不在Apple 开发者团队 `Example Corp (ABCDE12345)` 的 provision 里 → xcodebuild 报 `Device ... is not registered to your team` / `Provisioning profile ... doesn't include the currently selected device` → WDA 签不出来，**本来就应该走内置 CoreDevice 兜底**（`factory.default_drivers` 里 `CoreDeviceDriver.fallback=True`，截图 + HID tap/swipe/home/launch；iOS 26 不支持输入文字，iOS 27+ 支持）。此前两处 bug 导致没兜底成功：①`drivers/coredevice.py` 冻结态还用 `[sys.executable, "-m", "pymobiledevice3", ...]`（usbmux 枚举与 launch）→ 冻结后 `phonectl -m ...` 无效 → 设备不出现 CoreDevice 条目；已改走 `pmd3.cmd()`（`tests/test_embedded_bundle.py::test_coredevice_driver_uses_pmd3_in_frozen`）；②`wda_guide` 之前总读主设备 state（18110）→ 弹层误报「WDA 已连接」，已加 `resolve_state_dir` 读每台设备自己的 state（18111）。源码态实测 `CoreDeviceDriver().list_devices()` 列出两台（TestPhoneB 26.2.1 / 设备 A 的 iPhone 16 Pro 27.3），`screenshot_jpeg` 对两台都返回 JPEG（144KB / 173KB）。
- 验收：`tests/test_wda_guide.py`（14 条：全部分类矩阵含 `device_not_registered`、多设备 state 目录与端口、`last_job` udid 过滤与回退、`local_port` 拼 URL、API 401/200/404、repair 响应带 guide、rebuild 透传、doctor hint、前端接线与无外链）；`tools/web-e2e.py --wda-guide`（fake iOS 设备 + 真实 HTTP 服务 + headless Chrome）：按钮出现 → 弹层打开 → 标题「iPhone 还没有信任 WDA 的开发者证书」→ 6 条步骤 → 4 个按钮 → 最近任务含 `invalid code signature` → 无 console error，截图核对排版。

## 11. Agent 会话在 app 内打开

- 以前设备墙顶栏「Agent 会话 ↗」是 `target=_blank` 链接，Electron `setWindowOpenHandler` 把所有 http(s) 外链交给 `shell.openExternal` → 跳到系统浏览器。现在：
  - `main.js` 新增 `isAgentEntryUrl()` / `resolveAgentEntry()` / `openAgentWindow()`：点击 `/agent/entry`（或 /agent/... 链接、菜单「PhoneCtl → 打开 Agent 会话」）时，主进程先 `fetch(entryUrl, {redirect:'manual', signal: AbortSignal.timeout(5000)})` 解析 302 到带 token 的 8830 地址；503（agent-web 没起）弹中文提示（跑 `scripts/agent-web.sh`）；否则开 **app 内 BrowserWindow**（1360×920，`contextIsolation/sandbox` 开、无 preload，标题「PhoneCtl Agent · 手机控制」）。
  - **每次点都重新开窗口**：先 `close()` 旧 Agent 窗口再建新窗口（旧 closed 回调只在 `agentWindow === win` 时清空引用，避免竞态）。原因：`/agent/entry` 跳转 URL 带一次性 token，复用旧窗口再 `loadURL` 可能失效/页面陈旧；会话历史在 DSH 服务端（左侧会话列表），关窗不丢对话。主窗口关闭时连带关闭 Agent 窗口（app 退出）。
  - Agent 窗口内：本机回环链接（8830 内部跳转 / 登录回调）留在窗口内；`/agent/...` 走 `openAgentWindow`；外部 http(s) 仍走系统浏览器。
  - `PHONECTL_ELECTRON_NO_WINDOW=1` 时 Agent 窗口也隐藏（自动化验收用）。
- 说明：打包版**已随包内置** Agent 会话页运行时——`Contents/Resources/agent/dsh`（npm `@deepseek-ai/dsh@0.4.0-alpha.1` 按 `packaging/desktop/agent.lock.json` 锁版本 + fork 的客户端插件 `@deepseek-ai/dsh-client-ui-phone-ctl`，由 `packaging/desktop/prepare_agent.py` 装配）与内置 **Node 24.22.3**（dsh engines 要求 `^24.22.3 || >=26.13.1`）。点「Agent 会话」（菜单或设备墙 `⋯ → Agent 会话 ↗`）时 Electron **懒启动**：`/agent/entry` 503 → 用边车起 `phonectl agent-web`（`PHONECTL_DSH_DIR=Resources/agent/dsh`）→ 起 `phonectl mcp`(8841) + `node .../dsh/lib/bin.js --profile web --patch … --no-open --port 8830` → 读 stdout 的 `dsh web: <url>` 写 `chat/agent-url.txt` → 轮询 `/agent/entry`（最多 45s）后开 app 内窗口；退出时（`before-quit`）`stopAgentService()` 一起收掉。源码态仍可用 `scripts/agent-web.sh`，两边等价。**端口冲突**：8830 若被别的进程占用（如源码态旧 dsh、其他服务），`agent-web` 不会去复用别人的服务，而是改用 8831–8850 里第一个空闲端口并覆盖写 `chat/agent-url.txt`（`/agent/entry` 跟着跳新端口）；只有 `chat/agent-web.state.json` 里的 pid 还活着且端口一致时才算「自己的实例」直接复用（旧 dsh 曾带着错误的 `DEEPSEEK_BASE_URL=https://api.deepseek.com` 让对话 404，所以不能凭端口通就复用）。
  **LLM 凭据**：dsh 子进程继承 `DEEPSEEK_API_KEY`（环境有就用）；没有则取设备墙「⋯ → AI 设置」写入的 `<数据目录>/llm.json` 的 api_key；`DEEPSEEK_BASE_URL` 会归一成 Anthropic 地址（官方 `https://api.deepseek.com` → `.../anthropic`，其它自定义 OpenAI 兼容 base 不透传），也可在 Agent 页 左下「更多 → 设置 → 模型」里直接填 key（DSH 自己存 credentials）。

## 12. 限制（如实）

- 未做 Apple 公证（无证书）→ 首次右键打开；`spctl` 为 `rejected`；Electron 壳公证还需 hardenedRuntime + entitlements，未验证。
- dmg 体积约 350MB / 解压后 `.app` 约 714MB（Electron/Chromium + Node.js 22 + ONNX Runtime/RapidOCR + pymobiledevice3 各占一部分）；**打包前磁盘要留 ≥3GB 可用空间**（空间不足时 `codesign` 会报 `internal error in Code Signing subsystem`、`hdiutil create` 会报「设备上无剩余空间」，`tests/test_desktop_packaging.py::test_build_dmg_contains_readme` 也会跟着挂——都不是代码问题，先 `df -h` 清盘；本机常见可清的是 `~/Library/Caches/{qoder-updater,qoder-cn-updater,Yarn,pip}`、`~/.cache/phonectl/bins/*.zip` 归档与 `dist/**/_stage`）；第一次构建需要 `npm install`（约 370MB `node_modules`，不入 git）与 Node 18+；`ELECTRON_MIRROR` 可换源。
- 边车打包已 `--exclude-module torch/onnx/jedi/psycopg`（不训练视觉模型就不需要，torch 一个就 459MB）；`pymobiledevice3` 是 GPL-3.0（如实登记在 `THIRD_PARTY_LICENSES.md`；再分发请自行评估 GPL 义务）。
- iPhone WDA 路线的首次编译/签名仍需本机 **Xcode**（`xcodebuild`，App Store 引导），打不进包；不想装 Xcode 走 CoreDevice（内置 pymobiledevice3，免 Xcode）。内置视觉服务是**懒加载**（首次 OCR 约 7s，热态百毫秒级）。
- WDA 的 USB forward 需要 `node`（已内置 22.19.0 ✓）与 `npm`（**未内置**；Electron 壳 PATH 会补 homebrew/nvm 的 npm，干净机器上若没有 npm，WDA 启动会提示安装 Node.js + npm；CoreDevice 路线不需要）；另外 WDA runner 在设备上需信任开发者证书（7 天签名过期需 rebuild），否则 job 报 `invalid code signature / profile not explicitly trusted`。
- 只发 macOS arm64；Intel 需另外配置（electron-builder `arch: x64` + x86_64 的 adb/ffmpeg）。
- 只内置 `phonectl` 本体，不含 `services/*`（billing/cloud/audit/market/licensing/vision 仍是独立服务/Docker）。
- iPhone 免 Xcode 的 CoreDevice（内置 pymobiledevice3）已在冻结 dmg 上真机走通（list / get-device-info / 截图，iPhone 16 Pro iOS 27.3）；WDA 路线仍需本机 Xcode。
- Windows 客户端（M4.5）：资产锁/打包脚本/PowerShell 更新脚本/Electron 适配 + `scripts/build-win.ps1`/`ci-windows.ps1`/`client-smoke.py --zip`/zip README+布局校验/`release.sh --win-zip` 已落地并单测；**仍未在真 Windows 机器出包/实测**（验收步骤见 `docs/release.md` §8）；Windows 上的 iPhone（M4.6）未做。
- 自动更新只在打包运行时可用；源码/仓库模式只能用 `--download` 手工装；Electron 壳与原生壳的 `.app` 都能被交接脚本替换，但**跨壳替换未实测**（原生壳 → Electron 壳的更新建议直接重装 dmg）。
- `web/` 打包后是只读资源（边车 `_internal/web`，Electron 只当浏览器），网页改动随版本发布。
- 应用层回滚靠 manifest `latest` 指回旧版本；数据迁移见 `docs/upgrade.md`；许可清单见 `THIRD_PARTY_LICENSES.md` 与 `docs/oss-choices.md`。
