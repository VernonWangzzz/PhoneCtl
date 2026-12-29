# 样例脚本与流程（M23 样例库）

## 目录

- `scripts/*.js`：Android Agent JS 脚本（Rhino，全局 API 见 `agents/android/README.md`）
  - `hello.js`：最小示例（`params.name`/`params.a`，返回 `2*a`）
  - `settings_search.js`：打开系统设置 → 搜索「蓝牙」并校验 screenText
  - `color_find.js`：`findColor(color, tolerance, roi)` 找色（默认 `#F1F0F7`）
  - `ocr_page.js`：`ocr(lang)` OCR 并打印前 3 块
  - `file_roundtrip.js`：`filePush/fileList/filePull/fileDelete` 往返
  - `float_demo.js`：`showFloat(text, title, buttons)` → `hideFloat()` → `toast()`
- `flows/*.json`：控制面 JSON 流程
  - `demo.json` 内含 `demo-observe`（跨平台只读）、`android-settings`（`com.android.settings`）、`ios-settings`（`com.apple.Preferences`）

## 用法（在仓库根目录）

```bash
# JS 脚本：经 Android Agent 下发（需要 Agent 在线 / adb reverse）
.venv/bin/python -m phonectl js --device android-<agent-id> --file examples/scripts/hello.js --params '{"name":"Ada","a":21}' --wait-s 5

# 流程：跨平台只读示例
.venv/bin/python -m phonectl run --flow demo-observe --flows examples/flows/demo.json --device <device-id>

# 线性执行 Android 设置流程（会操作真机，请先确认当前设备状态）
.venv/bin/python -m phonectl run --flow android-settings --flows examples/flows/demo.json --device <android-device-id>

# 明文/加密：加 --encrypt（需控制面与 APK 配置相同的 PHONECTL_SCRIPT_KEY）
```

也可以把 `examples/flows/demo.json` 通过 Web 设备墙侧栏或 `POST /flows/{name}/run?flows=...` 使用；流程文件是 flat JSON `{流程名: {description, steps}}`。

## 注意

- `settings_search.js` 假设系统语言为中文；其他语言请把 `设置/搜索设置/蓝牙` 替换为对应文案。
- `float_demo.js` 需要悬浮窗权限：`adb shell appops set io.phonectl.agent SYSTEM_ALERT_WINDOW allow`。
- 流程 `android-settings` / `ios-settings` 会打开系统设置页面；`demo-observe` 仅读屏。
- `tests/test_examples.py` 会校验所有样例脚本语法（`node --check`）与流程 schema。


## 真机验证（2026-12-22，Android Agent）

`.venv/bin/python -m phonectl js --device android-a1b2c3d4e5f60718 --file examples/scripts/hello.js --params '{"name":"Ada","a":21}' --wait-s 5`
→ `[log] hello phone-ctl: Ada` / `state=finished duration_ms=64` / `result: 42`。
