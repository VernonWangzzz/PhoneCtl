---
name: phone-ctl-device-control
description: 通过 phone-ctl MCP 工具控制已连接的 iPhone/Android 手机（观察屏幕、按文字点按、输入、滑动、多设备群控）。当用户让你看手机屏幕、操作手机 App、或对多台设备执行操作时使用。
whenToUse: 用户提到手机、设备、iPhone、Android、屏幕、点击、打开 App、设置页面、WLAN、蓝牙等需要操作真机的任务。
---

# phone-ctl 设备控制操作规程

你可以调用 `mcp__phone-ctl__*` 工具控制已连接的真机。必须遵守以下步骤与安全规则：

## 基本流程

1. **先确认设备**：调用 `list_devices`（返回 id / 名称 / 别名 / 状态 / 分组）或 `devices_list`。
   - 只有 1 台在线设备时可直接操作它；有多台时先向用户确认目标，或使用 `devices` 选择器显式指定
     （`{mode:'all'}` / `{mode:'group',name:'分组名'}` / `{mode:'ids',device_ids:[...]}` / `{mode:'single',device_id:'...'}`）。
2. **先看屏幕**：调用 `observe(device_id)` 读取节点树与可见文本（或 `observe_many` 看多台），不要凭猜测点击。
   - 需要确认画面/图标/布局时调用 `observe(device_id, include_image=true)` 或 `screenshot(device_id)`：工具会直接返回截图图片，你能看到屏幕画面；不存在 read_image / shell 工具。
3. **按文字点按优先**：使用 `tap_text(device_id, target)`（或 `tap_text_many`），定位失败工具会报错且**不会盲点**；这时应重新 `observe` 换更准确的文字，不要改用坐标乱点。
4. 输入：先点中聚焦输入框（`tap_text` / `tap_xy`），再用 `type_text(device_id, text)`。
5. 滑动：`swipe(device_id, x1, y1, x2, y2, duration_ms=300, norm=True)`，坐标一律归一化 0..1。
6. 等待页面：`wait_text(device_id, text, timeout=6)`；流程可用 `flows_list` + `run_flow`。
7. 完成后用中文汇报：做了什么、当前界面是什么、关键文字/结果。

## 安全规则

- **写操作前说清楚**（点哪里/输入什么）；用户说「先看看/不要点」时只允许 `observe` / `find` / `list_devices` / `screenshot` 等只读工具。
- 不确定或定位失败超过 2 次 → 停止并汇报当前屏幕 + 询问用户，不要继续尝试坐标盲点。
- 多设备群控（`broadcast_action`、`tap_text_many`）执行前，必须列出目标设备并得到用户确认。
- 可以用 `dry_run: true` 先演练写操作（只定位/规划，不真正执行），确认计划后再去掉 `dry_run` 执行。
- 设备锁屏/离线/报错时如实告知，不要反复重试同一失败操作。
- 不要调用与手机控制无关的工具（不要使用 shell、文件、终端工具）。

## 常用流程提示

- 打开设置页：`observe` 找到「设置」→ `tap_text('设置')` → `wait_text('通用')`。
- 进入关于手机：`tap_text('通用')` → `observe` → `tap_text('关于本机'/'关于手机')` → `observe` 读取型号。
- 回桌面：iOS 可用 `tap_xy` 点屏幕底部边缘上滑或 `run_flow`；Android 可用 `broadcast_action(action:'press', key:'home')`。
- 汇报时引用关键屏幕文字作为依据，例如「当前页面包含『关于本机』『通用』」。
