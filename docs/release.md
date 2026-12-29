# 发布清单（v0.1.0 起）

一条命令出三件套 + manifest + tag。脚本：`scripts/release.sh`（bash 3.2 兼容，macOS 自带 bash 可跑）。
配合文档：`docs/desktop.md`（桌面包/签名/公证细节）、`docs/deploy.md`（服务端私有化与集群）、`docs/upgrade.md`（升级检查与数据迁移）。

## 1. 一条命令

```bash
cd ~/phone-ctl
bash scripts/release.sh                              # 门禁 + macOS dmg（独立运行时）+ 文档站 + manifest + 本地 tag
bash scripts/release.sh --apk --ws-url ws://10.0.0.5:8840/agent/v2/ws \
  --app-id com.example.agent --app-name "示例助手" --icon icon.png   # 追加 Android release APK
bash scripts/release.sh --dry-run                    # 只看计划，不构建/不写文件/不打 tag
```

产物（默认 `dist/releases/v<版本>/`，`dist/` 已 gitignore，每次现打）：

| 产物 | 说明 | 前置 |
|---|---|---|
| `PhoneCtl-<版本>.dmg` | **Electron 窗口壳**（`main.js` + `app.asar`）+ PyInstaller 边车（`Contents/Resources/bin/phonectl`，内置 `web/`、adb、ffmpeg(LGPL)、scrcpy-server、**Node.js 22、pymobiledevice3、iPhone-use、RapidOCR+ONNX Runtime+YOLOX 模型**、`licenses/`）；dmg 根目录附 `README.txt`（首次打开说明）；默认 `--sign-identity -`（ad-hoc）；体积约 350MB（打包前确认磁盘 ≥1GB 可用） | `.venv/bin/pip install "pyinstaller>=6.11"` + `packaging/desktop/electron` 里 `npm install`（Node 18+，可用 `ELECTRON_MIRROR`）；`bins.lock.json` 已登记平台产物 |
| `<app-id>-<版本>-release.apk` | 正式签名 APK（`make_variant.py --release`），`apksigner verify` 校验并打印证书指纹 | `--apk --ws-url`；Android SDK + Gradle 8.13 缓存 |
| `docs-site/` | 静态文档站（用户手册，直接丢静态托管/内网） | 无 |
| `release-manifest.json` | `phonectl upgrade --check` 读的离线 manifest：`latest` / `downloads{darwin-arm64,android}`（url/sha256/size）/ `notes` | 无 |
| `SHA256SUMS` | 全部产物 sha256 | 无 |

步骤顺序：`[1/5]` `scripts/ci.sh` 门禁（compileall + pytest + Android JVM 单测）→ `[2/5]` 桌面包 → `[3/5]` APK → `[4/5]` 文档站 → `[5/5]` manifest/SHA256SUMS/git tag。

## 2. 强客户端发布（`--client`，发用户用这个）

`--client` = **Electron 窗口壳**（`packaging/desktop/build_electron.py`：PyInstaller 边车 + `electron-builder --mac dir` + codesign + dmg；**不复用** `--runtime-dir`）+ 构建前按 `packaging/desktop/bins.lock.json` 校验/获取内置二进制（`fetch_bins.py --verify/--fetch`）+ 图标 + 内置 `web/`、`runtime/js/`、`scrcpy-server`、adb、ffmpeg(LGPL) + `Contents/Resources/licenses/` + 构建后自动跑 `tools/client-smoke.py`（打印内置汇总）与 `tools/electron-smoke.py`（结构 + 边车自检含 `sidecar_pmd3_help`/`sidecar_bundled{node,coredevice,vision_embedded,iphone_use}` + 隐藏窗口真启动含内置视觉 `/health`、Electron CDP `/json/version`、退出后端口释放）。旧「原生启动器 + 浏览器」壳用 `--native` 保留。

```bash
bash scripts/release.sh --client --notes "PhoneCtl 0.2.0 内测"
# 有 Apple 证书时（未公证版请在交付说明写「首次右键打开」）：
bash scripts/release.sh --client --version 0.2.0 --notes "…" \
  --sign-identity "Developer ID Application: <Name> (<TEAM>)" --notarize --keychain-profile AC_NOTARY
```

dmg 步骤末尾应看到（缺任何一项都会中止）：

```
  ✔ dist/releases/v0.2.0/PhoneCtl-0.2.0.dmg
  … client-smoke：挂载 dmg + cwd=/ + 干净数据目录 + PATH 剥空起 serve 验端点
{"ok": true, …, "scrcpy_bundled": true, "adb_bundled": true, "ffmpeg_bundled": true, "doctor_ok": true, "errors": []}
  ✔ web 资源已内置 / ✔ scrcpy 已内置 / ✔ adb 已内置 / ✔ ffmpeg(LGPL) 已内置 / ✔ client-smoke ok
  … electron-smoke：Electron 壳结构 + 边车自检 + 隐藏窗口真启动（验 /health、/devices、/client/status 与退出清理）
{"ok": true, …, "app_asar": true, "sidecar_exe": true, "codesign_signature": "adhoc", "sidecar_doctor_ok": true,
 "launch_health": true, "launch_devices_200": true, "launch_frozen": true, "launch_port_freed_after_quit": true, "errors": []}
```

发出去之前验 6 步（详细机制见 `docs/desktop.md`）：

| # | 步骤 | 命令 / 观察 |
|---|---|---|
| 1 | 重新构建，别复用旧运行时 | `--client` 预设已强制不带 `--runtime-dir` |
| 2 | 挂载 dmg 看内容 | 根目录有 `PhoneCtl.app`、`Applications` 软链、`README.txt`；`PhoneCtl.app/Contents/Resources/licenses/` 有 `THIRD_PARTY_LICENSES.md`、`NOTICE.txt`、`COPYING.LGPLv2.1`、`scrcpy-server-README.md` |
| 3 | 无人值守验收 | `.venv/bin/python tools/client-smoke.py --dmg … --json` 与 `.venv/bin/python tools/electron-smoke.py --dmg … --json` 全 true（后者含真启动 + 内置视觉/CDP 端口 + 退出后端口释放） |
| 4 | 干净用户首次启动 | 拷 dmg 到另一台 Mac/另一个用户 → **右键 → 打开**（未公证版）→ **PhoneCtl 窗口**打开带 token 的设备墙（Dock 图标/Dock 菜单、无地址栏）；关窗后 `lsof -i tcp:8840` 无残留；`~/Library/Application Support/phone-ctl/` 出现 `token`、`desktop-serve.log` |
| 5 | 更新 | 设 `PHONECTL_UPDATE_MANIFEST=<release-manifest.json>` 后打开「⋯ → 关于」：能检查/下载更新（打包运行时才有「安装并重启」） |
| 6 | 签名状态 | `codesign -dv <挂载>/PhoneCtl.app`：ad-hoc 显示 `Signature=adhoc`、`TeamIdentifier=not set`（交付说明必须写「首次右键 → 打开」，备用 `xattr -dr com.apple.quarantine /Applications/PhoneCtl.app`）；有证书时应 `spctl -a -vv` → `accepted` |

交付说明至少写清：**首次右键打开**、数据目录在哪、服务只起在本机 `127.0.0.1:8840`（关掉即停，再双击会再起）、许可清单在 `Contents/Resources/licenses/`。

## 3. 选项要点

| 选项 | 作用 |
|---|---|
| `--version X.Y.Z` | 默认读 `pyproject.toml`；**不会改源码版本号**，与 `pyproject` 不一致会告警（`phonectl.__version__` 才是 `upgrade --check` 比较的值，发正式版先改 `pyproject.toml`） |
| `--out DIR` | 输出目录（默认 `dist/releases/v<版本>`） |
| `--no-gate` / `--no-tag` / `--no-docs` / `--no-dmg` | 跳过对应步骤 |
| `--runtime-dir DIR` | 复用已构建的 PyInstaller onedir（省几分钟，**里面是当时的代码**，发行前别用旧目录） |
| `--sign-identity ID` / `--no-sign` / `--notarize --keychain-profile P` | 签名与公证（Developer ID + notarytool 需 Apple 开发者证书与凭据，见 `docs/desktop.md`） |
| `--client` | 强客户端预设：`--standalone`（不复用运行时）+ 内置二进制校验/获取 + 图标 + licenses + dmg 后自动 `client-smoke` 与内置汇总（`--no-dmg` 时跳过 smoke） |
| `--client-smoke` | 单独指定构建完 dmg 就跑 `tools/client-smoke.py`（不带 `--client` 也可用） |
| `--native` | 桌面包改回「原生启动器 + 浏览器」壳（`build_app.py --standalone`）；默认是 Electron 窗口壳 |
| `--electron-smoke` | 构建完 dmg 再跑 `tools/electron-smoke.py`（`--client` 已默认开启） |
| `--shell` | 壳版启动器（依赖仓库 `.venv`），只适合内测 |
| `--ws-url URL` | **`--apk` 时必填**；默认 `ws://127.0.0.1:8840/agent/v2/ws` 在手机上是手机自己，装上去连不上控制面 |
| `--app-id/--app-name/--icon/--version-code` | APK 变体（versionCode 默认 `major*10000+minor*100+patch`） |
| `--apk-token` / `--script-key` | 写进 APK 的 token / 脚本解密密文密钥（内测用，见第 4 节） |
| `--keystore / --ks-pass` | 指定 JKS；默认 `packaging/android/keystores/<app-id>.jks`（首次自动生成，`.pass` 0600，**不入库**） |
| `--url-base URL` | manifest 里下载地址前缀；默认 `file://` 绝对路径（本机可直接 `upgrade --check` 自测） |
| `--push` | 构建成功后 push 当前分支 + tag（默认不 push） |

只重写 manifest 的下载前缀（产物已在 `dist/releases/v<版本>/` 里，不重新构建）：

```bash
bash scripts/release.sh --no-gate --no-dmg --no-docs --no-tag --url-base https://dl.example.com/phonectl/v0.1.0
```

## 4. 发出去之前逐项核对

| # | 检查项 | 怎么验 | 现状 |
|---|---|---|---|
| 1 | 门禁绿 | `bash scripts/ci.sh`（或 `make ci`），全量 pytest + Android 单测 | ✅ 本地可跑；远端 Gitee 未跑过 CI |
| 2 | 版本号一致 | `pyproject.toml` 的 `version` == `--version` == tag | 现为 `0.1.0` |
| 3 | 桌面包能起 | 装到干净机器/另一个用户：**右键 → 打开**（未公证版）→ 自动 `setup` → `serve` → 浏览器打开带 token 的设备墙；dmg 内 `README.txt` 就是这段说明；`codesign -dv` 看签名 | ⚠ 默认 ad-hoc，Gatekeeper 拦一次需右键打开；Developer ID 真实公证未跑过（无证书）；`tools/client-smoke.py --dmg …` 已覆盖挂载+端点+内置二进制 |
| 4 | APK 指向正确控制面 | 装机后 `/agents` 能看到该设备；`--ws-url` 必须是手机可达地址（局域网 IP/域名，别写 127.0.0.1） | ✅ 变体/签名/真机安装验过 |
| 5 | APK 授权步骤写进交付说明 | 装完要在手机上开无障碍 + 授权 MediaProjection（选「整个屏幕」）；**重装/force-stop 会清掉授权** | 见 `docs/android.md` |
| 6 | keystore 已备份 | `packaging/android/keystores/<app-id>.jks` + `.pass` → 离线备份 | ⚠ 丢了无法升级同包名应用 |
| 7 | 真机冒烟 | `bash scripts/start-all.sh` → `tools/web-e2e.py`；或 `tools/soak-real.py` 只读巡检 | ✅ 曾 30 分钟真机交互 soak 0 失败 |
| 8 | manifest 自测 | `.venv/bin/python -m phonectl upgrade --check --manifest dist/releases/v<版本>/release-manifest.json` | ✅ 脚本打印该命令，file:// 可直接读 |
| 9 | 用户手册 | `docs-site/index.html` 与产物一起交付 | ✅ 23+ 页中文 + 英文概览 |
| 10 | 服务端（如需要） | `cp .env.example .env` 改占位 token → `docker compose up -d --build`（7 服务，仅绑 127.0.0.1）→ 前面加 Caddy/Nginx TLS | ✅ 本机起过栈；⚠ 反代示例未实测，容器内驱不了 USB 真机 |
| 11 | 数据/配置备份 | 升级用户：`phonectl backup`；旧库结构：`phonectl upgrade --migrate`（迁移前自动备份，幂等） | ✅ 见 `docs/backup.md`、`docs/upgrade.md` |

## 5. 当前仍未打通（发给外部客户前要补）

| 缺口 | 证据 | 影响 |
|---|---|---|
| 桌面包没有 Developer ID 签名/公证 | 当前 dmg 为 ad-hoc（`Signature=adhoc`、`TeamIdentifier=not set`，`spctl` → `rejected`）；真实公证从未执行；Electron 壳公证还需 hardenedRuntime + entitlements（未验证，`--notarize` 对 Electron 显式拒绝） | 用户首次打开被 Gatekeeper 拦（已写进 `README.txt`：右键打开） |
| Windows 包需在 Windows 机器上构建并验收 | 打包链已就绪并有单测：`scripts/build-win.ps1`（fetch_bins → `build_win.py` → `client-smoke.py --zip` → `release_manifest`）、`README.txt`/布局校验/sha256、`release.sh --win-zip`；**PyInstaller 边车不能交叉编译**，尚未在真 Windows 上出包/跑验收清单（`docs/release.md` §8） | Windows 用户暂缺安装包；出包 + 验收完即可纳入同一 manifest（`win32-amd64`） |
| 自动更新覆盖 macOS 打包版 + Windows 绿色 zip（未真机验） | macOS：dmg + 交接脚本（校验 codesign/Identifier/Team）；Windows：`.zip` → `apply_update_win()` + `handoff-update.ps1`（2026-12-28 修复 `current_install_dir` 在 Electron 布局下取 `<安装>\resources\bin` 的缺陷）；源码模式不支持；增量更新未做 | 更新源 `PHONECTL_UPDATE_MANIFEST` 要对外可达；Windows 交接脚本需在真 Windows 上实跑验收一次 |
| 分发鉴权 | APK 的 `--token` 写在 `BuildConfig`；控制面用 `PHONECTL_TOKEN` / 租户 key 鉴权 | 对外分发需自行管理 token 与访问控制 |
| 桌面包只内置 `phonectl` 本体 | `docs/desktop.md` 限制栏 | `services/*`（授权签发/市场/审计）仍要另起 Docker 单独部署 |
| 容器内无 USB 设备访问 | `docs/deploy.md` 限制栏 | 私有化部署只能收 Agent 出站；要驱 USB 手机得本机 `phonectl serve` |

## 6. 常见坑

- **版本号只改一处不算完**：`pyproject.toml` 是 `phonectl.__version__` 的来源，`--version` 只改安装包/plist/manifest/tag；两者不一致时 `upgrade --check` 永远显示「有更新」。
- **`--runtime-dir` 复用旧运行时**：里面是打包当天的代码，改了 `web/`、`phonectl/` 后必须重新 `--standalone`。
- **bash 3.2**：脚本里变量后面紧跟中文字符会当变量名一部分，必须写 `${VAR}`（`scripts/release.sh` 已按此写法）。
- **APK 变体脚本被强杀**：`make_variant.py` 临时替换 `res/mipmap-*`，异常中断后用 `git checkout -- agents/android/app/src/main/res/mipmap-*` 还原图标。
- **tag 建在脏树上**：脚本检测到 `git status --porcelain` 非空会跳过打 tag 并提示，先提交再打。
- **manifest 尺寸上限**：`upgrade` 只读 ≤256KB 的 manifest，不要往里塞下载列表以外的东西。

## 7. 回滚

- 应用层：manifest 的 `latest` 指回上一个版本（旧 dmg 保留在各自 `dist/releases/v<旧版本>/`），用户重装旧包。
- 数据层：`phonectl restore <备份.zip>`；PostgreSQL 路径用 `phonectl db restore --archive ... --postgres ...`。
- 服务端：`docker compose down` 后 checkout 上一个 tag 重新 `up -d --build`（先 `phonectl db backup`）。

## 8. Windows 绿色 zip（打包链就绪；需在 Windows x64 上构建与实测）

- 一键（Windows 仓库根）：`powershell -ExecutionPolicy Bypass -File scripts\build-win.ps1 -Version <ver>` —— 内含资产校验/下载、边车 PyInstaller、electron-builder `--win zip --x64`、追加 `README.txt`、布局校验、sha256、`client-smoke.py --zip`、`release_manifest.py`。
- 手动步骤：`fetch_bins.py --fetch --platform windows-x86_64` → `build_win.py --out dist/releases/v<ver> --version <ver>` → `client-smoke.py --zip ...`（边车不能交叉编译，必须在 Windows 上跑；`electron-builder.cmd`/`npm.cmd` 经 `cmd /d /s /c` 与 `shutil.which` 调用）。
- 纳入同一次发布：macOS 侧 `bash scripts/release.sh --win-zip <zip>` 或 `release_manifest.py` 扫描产物目录 → manifest `downloads["win32-amd64"]` + `SHA256SUMS`。
- 更新：`client update --check/--download/--apply` 按 `.zip` 分派到 `apply_update_win()`（`handoff-update.ps1`；安装目录取 Electron 安装根，`main.js` 注入 `PHONECTL_INSTALL_DIR`）。
- v1 支持范围（写入 zip 根 `README.txt`）：Android（adb / Agent APK / scrcpy）+ Web（Chrome CDP）+ 控制面/设备墙/流程/脚本/AI/MCP；**不含** iPhone 自动化（Windows 版 M4.6 另立项）、PC 驱动（Windows UIA 未实现）、Authenticode 签名（SmartScreen 说明见 README）。
- 验收步骤与已知限制见本节；构建脚本 `scripts/build-win.ps1` / `packaging/desktop/build_win.py`。
