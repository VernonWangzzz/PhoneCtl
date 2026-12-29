# packaging

Android APK 变体打包（包名/图标/名称/加密）、iOS 签名向导、桌面安装包、发布与 THIRD_PARTY_LICENSES。状态：M16/M19/M23 实现。

## packaging/android · Agent 变体打包

`make_variant.py` 用 Gradle `-P` 属性构建可自定义 **应用名 / 包名 / 图标 / 版本号** 的 Android Agent APK（M16 打包对齐）。

```bash
python3 packaging/android/make_variant.py \
  --name "工作室助手" --app-id com.example.studio.agent --icon /path/to/icon.png \
  --version-name 1.2.3 --version-code 1 --token "$PHONECTL_TOKEN" --out dist
# 产物：dist/<app-id>-<version-name>-debug.apk（debug 签名）
```

- 不传 `--icon` 用内置默认图标；脚本用 Pillow 生成 mdpi..xxxhdpi 五档，临时替换 `app/src/main/res/mipmap-*/ic_launcher.png`，构建结束（含失败）自动恢复默认图标。
- `--ws-url` 覆盖 Agent 连接地址；`--skip-tests` 跳过 JVM 单测（默认 14 个）。
- Gradle 属性：`phonectlAppId` / `phonectlAppName` / `phonectlVersionName` / `phonectlVersionCode` / `phonectlWsUrl` / `phonectlToken`（`app_name` 由 `resValue` 生成，`strings.xml` 不再重复定义）；找不到 gradle 可设 `GRADLE_BIN`。
- 实测（2026-12-22，SM S931U / Android 15）：
  - 构建 `--name "工作室助手" --app-id com.example.studio.agent --icon /tmp/variant-icon.png --version-name 1.2.3` → `/tmp/phonectl-dist/com.example.studio.agent-1.2.3-debug.apk`（2.2MB）
  - `aapt2 dump badging`：`package: name='com.example.studio.agent' versionCode='1' versionName='1.2.3'`、`application-label:'工作室助手'`、五档 `application-icon-160..640`、`launchable-activity: io.phonectl.agent.MainActivity`
  - 图标校验：变体 APK 内 `res/mipmap-xxxhdpi-v4/ic_launcher.png` sha256 与默认 APK 不同（`bb3848cd…` vs `38247f1b…`）
  - 真机安装/启动：`adb install -r` 成功，`dumpsys package com.example.studio.agent` → versionName=1.2.3；`am start -n com.example.studio.agent/io.phonectl.agent.MainActivity` → `topResumedActivity=com.example.studio.agent/io.phonectl.agent.MainActivity`；验收后卸载变体
  - 默认构建复查：`aapt2` 仍为 `io.phonectl.agent` / `0.1.0` / `phone-ctl Agent`，图标已恢复默认
- 注意：
  - 改 `applicationId` 后是独立 App，无障碍/IME 组件前缀变成 `<app-id>/io.phonectl.agent.AccessibilityAgent`、`<app-id>/io.phonectl.agent.ImeService`；
  - 设备 id 仍取 `ANDROID_ID`，同一台手机同时装多个变体并接入控制面会撞设备 id；
  - 目前 debug 签名；生产签名需在 Gradle 增加 signingConfig；JS 加密/完整性校验尚未在此脚本实现。

## 正式签名（--release）

```bash
python3 packaging/android/make_variant.py --name "工作室助手" --app-id com.example.studio.agent \
  --icon /tmp/variant-icon.png --version-name 1.2.4 --release --out dist
# 首次自动生成 JKS：packaging/android/keystores/<app-id>.jks + .pass（0600，已 gitignore）
```

- Gradle：`app/build.gradle.kts` 读取 `phonectlStoreFile / phonectlStorePassword / phonectlKeyAlias / phonectlKeyPassword`，仅在提供 `phonectlStoreFile` 时创建并启用 `signingConfigs.phonectl`；`assembleRelease` 无 minify（后续可加 R8）。
- 脚本未指定 `--keystore` 时用 `keytool -genkeypair`（RSA 2048、有效期 10000 天、DN `CN=phone-ctl, OU=Agent, O=phone-ctl, C=CN`）生成 keystore，随机密码写入同目录 `<app-id>.pass`（0600）；已存在则复用 `.pass` 或 `--ks-pass/--key-pass`。
- 构建后用 `apksigner verify --print-certs` 校验并打印证书 SHA-256；产物 `<out>/<app-id>-<version>-release.apk`。
- 实测（2026-12-22）：
  - `--version-name 1.2.4 --release --skip-tests` → `com.example.studio.agent-1.2.4-release.apk`（1.7MB），37s
  - `apksigner verify` 通过：`Signer #1 certificate SHA-256 digest: c79ff98ae86c1bf1e42f91d83a9f5313c642cae6f621231b9a4112bdd558a9e9`
  - `aapt2 dump badging`：`package: com.example.studio.agent versionName=1.2.4`、`application-label:'工作室助手'`
  - 真机：`adb install -r` 成功，`dumpsys package com.example.studio.agent` → `versionName=1.2.4`；`am start -n com.example.studio.agent/io.phonectl.agent.MainActivity` → `topResumedActivity` 正确；验收后卸载变体，主 Agent 仍在线
- 注意：超时/被强杀时脚本的 finally 可能没机会恢复默认图标（曾发生）；恢复方法 `git checkout -- agents/android/app/src/main/res/mipmap-*`；keystore/.pass 不入库，请自行备份。
- 尚未实现：JS 字节码编译与 R8/资源混淆（当前已实现 AES-256-GCM 脚本解密，见下）。

## JS 脚本加密（AES-256-GCM）

- 控制面：`phonectl/script_crypto.py`，格式 `PCE1:` + base64(nonce[12] || ciphertext || tag[16])，密钥 = `SHA-256(PHONECTL_SCRIPT_KEY)`。
- 构建 APK 时传 `-PphonectlScriptKey=<secret>`（`make_variant.py --script-key` 或默认读环境变量 `PHONECTL_SCRIPT_KEY`），写入 `BuildConfig.PHONECTL_SCRIPT_KEY`。
- 控制面 `POST /agents/{id}/scripts/run {source, encrypt:true}` 或 CLI `phonectl js --encrypt`、Web 面板勾选「加密下发」→ 控制面加密后传 `PCE1:` 密文；Android `ScriptManager.load` 用 `ScriptCrypto.decrypt` 解密执行（明文脚本兼容）。
- 实测（2026-12-22）：
  - APK 以 `-PphonectlScriptKey=script-secret-1` 构建，控制面以 `PHONECTL_SCRIPT_KEY=script-secret-1` 启动
  - HTTP `encrypt:true` 脚本 `console.log('enc-live'); params.a*2` → `finished result 42 logs ['enc-live']`
  - CLI `phonectl js --encrypt --source "console.log('cli-enc'); params.x+1" --params '{"x":41}'` → `cli-enc / 42 / 28ms`
  - 错误密钥密文 `script.load` → `502 bad_request 脚本解密失败（密钥不匹配或密文被篡改）`
  - Web（headless Chrome 隔离 profile）勾选「加密下发」运行 → `state=finished · 27ms · result=42`，日志 `▶ 开始 / [log] web-enc / ■ 结束`
  - Kotlin `ScriptCryptoTest` 4 个（Python 向量互通/明文直通/错密钥/篡改/空密钥），全量 pytest 252 passed
- 安全说明：密钥内嵌 APK，仅防明文静态读取与传输篡改；真正的访问控制仍靠 token/会话与后续云端授权。


## packaging/desktop · macOS 桌面安装包（M23）

`build_app.py` 生成 `PhoneCtl.app`（shell 启动器：无参数启动/打开设备墙，有参数透传 phonectl）与可选 `.dmg`：

```bash
python3 packaging/desktop/build_app.py --out dist --dmg
```

详见 `docs/desktop.md`。首次启动向导：`python3 -m phonectl setup --non-interactive`（`--check` 只检查）。测试：`tests/test_setup.py`（5）、`tests/test_desktop_packaging.py`（3）。限制：启动器依赖仓库 `.venv`（未打包独立运行时），未做签名/公证与 Windows MSI。
