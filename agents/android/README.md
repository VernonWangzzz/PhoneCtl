# agents/android

Android 设备端 Agent（Kotlin / Gradle APK），通过无障碍服务与 WebSocket 连接控制面，实现节点读取、点按/滑动/输入、截图/推流、JS 脚本执行等能力。

## 目录与模块

- `app/src/main/java/io/phonectl/agent/`
  - `AgentRuntime.kt`：OkHttp WebSocket 连接控制面 `/agent/v2/ws`，处理 RPC：`device.info`、`device.screen_size`、`device.observe`、`device.repair`、`device.screenshot`、`ui.tap`、`ui.swipe`、`ui.text`、`ui.press`、`app.launch`、`js.eval` 等
  - `AccessibilityAgent.kt`：无障碍服务，节点树快照（type/label/name/value/rect/clickable/enabled/visible）、`dispatchGesture` 点按/滑动、`ACTION_SET_TEXT`、全局按键、`takeScreenshot`
  - `NodeSelector.kt`：节点选择器（text/contains/regex、desc、id、class、clickable/enabled/visible、exclude）
  - `JsRuntime.kt`：Mozilla Rhino 1.7.15（MPL-2.0）JS 运行时，支持指令计数超时中断、`device` 宿主桥
  - `AgentService.kt` / `MainActivity.kt`：前台服务与状态界面
  - `OverlayManager.kt` / `ImeService.kt` / `ScreenStreamer.kt` / `ScriptManager.kt` / `ScriptCrypto.kt` / `ColorMatcher.kt` / `DeviceBridge.kt`：悬浮窗/HTML 模板、输入法、画面推流、脚本生命周期与 AES-GCM 加密、找色、文件桥
- 依赖：Rhino 1.7.15、OkHttp 4.12.0；compileSdk 36 / minSdk 26 / Kotlin 2.2.21 / AGP 8.13.2 / Gradle 8.13
- 单元测试（JVM）：`ColorMatcherTest`、`JsRuntimeTest`、`NodeSelectorTest`、`ScriptCryptoTest`

## 构建

需要 Android SDK（`ANDROID_HOME` 或 `local.properties` 里的 `sdk.dir`）与 Gradle 8.13：

```bash
cd agents/android
gradle --no-daemon testDebugUnitTest assembleDebug -PphonectlToken=phonectl
# 产物：app/build/outputs/apk/debug/app-debug.apk
```

- 可覆盖 Gradle 属性：`-PphonectlWsUrl=ws://...`（默认 `ws://127.0.0.1:8840/agent/v2/ws`）、`-PphonectlToken=...`（**不要把真实 token 写进仓库**）、`-PphonectlScriptKey=...`。
- 正式签名与自定义包名/名称/图标见 `packaging/android/make_variant.py`（用法见 `packaging/README.md`）。
- 或 `make test-android`（自动查找 Gradle）。

## 权限与使用注意

- 安装后需在系统设置开启无障碍服务（`io.phonectl.agent/io.phonectl.agent.AccessibilityAgent`）；**重装或 force-stop 后系统会清掉无障碍绑定**，需重新开启。
- 截图使用 Android 11+ 无障碍 `takeScreenshot`（无需 MediaProjection 弹窗，系统限制两次间隔约 1s）；推流默认走截图帧，可切换 MediaProjection + H.264。
- 悬浮窗需要 `SYSTEM_ALERT_WINDOW` 权限；自定义输入法（`ImeService`）可选启用。
- 无障碍与悬浮窗等能力仅用于你拥有或获授权操作的设备应用。
