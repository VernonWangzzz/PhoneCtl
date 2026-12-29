# PC（macOS）自动化驱动

`phonectl/devices/drivers/pc.py`：AppleScript/JXA + `screencapture`，无第三方依赖。

## 启用

```bash
export PHONECTL_PC_DRIVER=1
phonectl devices      # 显示 pc-main（platform=pc）
```

```python
from phonectl.devices.drivers.pc import PcDriver
d = PcDriver()
d.list_devices()                  # [Device(id="pc-main", platform="pc", meta={width,height,os})]
d.screen_size("pc-main")          # JXA ObjC NSScreen -> (w, h)（进程内缓存）
d.screenshot("pc-main")           # screencapture -x -t png -> bytes；screenshot_jpeg 转 JPEG
d.observe("pc-main")              # Observation(width=w,height=h,nodes=[])，文本定位配合 OCR 链
d.tap("pc-main", 0.5, 0.5)        # 归一化 -> 像素；CGEventCreateMouseEvent down/up
d.swipe("pc-main", 0.1, 0.1, 0.9, 0.9)
d.type_text("pc-main", "你好")     # 剪贴板 + Cmd+V（支持中文/emoji）
d.press("pc-main", "enter")       # enter/return/tab/space/escape/backspace/方向键
d.launch("pc-main", "Safari")     # open -a Safari；路径则 open <path>
```

## 权限（macOS 系统设置 → 隐私与安全性）

- **屏幕录制**：给终端/宿主 App 授权才能 `screencapture`；未授权时 `screenshot()` 抛 `DriverError` 并提示授权路径
- **辅助功能**：给终端/宿主 App 授权才能注入鼠标/键盘（CGEvent/System Events）；未授权时 `tap/swipe/type/press` 抛 `DriverError` 并提示
- 本仓库测试用可注入 `runner(cmd)` 验证命令构造与错误提示；真实 `screen_size` 在 macOS 上用 JXA `NSScreen` 实测通过（不依赖上述权限）

### TCC 授权踩坑（macOS 宿主 App）
- 进程树：宿主 app（如 Electron 壳 / `Hermes.app`）→ 工具进程 `python3` → `/bin/bash`；TCC 按 responsible process 归属到宿主 app，所以要在系统设置里给该 app 授权，而不是给 Terminal。
- **ad-hoc 签名的 app 权限绑 cdhash**：app 一重建/更新 cdhash 就变，旧的「辅助功能」条目会失效；`log show --predicate 'subsystem == "com.apple.TCC"'` 会看到 `Failed to match existing code requirement`。解决：在辅助功能列表里删掉旧条目，再重新添加新 app。
- **屏幕录制**授予后 macOS 还会弹一次「“<App>”正在请求…直接访问屏幕和音频」对话框，需要点「允许」（`screencapture` 在点允许前就已经能用，但弹窗不点会周期性再弹）。
- 授权生效存在几秒延迟（实测 10:28:19 写入 Modify 事件，10:30:32 的 `osascript` 才通过）；两个权限互相独立：`screencapture` 通不代表 `System Events` 通。

## 限制（如实）

- `observe` 无无障碍节点/文本（未接入 AXUIElement），文本定位需配合 OCR/视觉感知链
- `swipe` 为鼠标拖拽模拟（非触控板手势/滚轮）
- `press` 只支持单键（enter/tab/space/escape/backspace/方向键），无组合键（Cmd+S 之类需另走 System Events）
- `type_text` 走剪贴板 + Cmd+V，会覆盖用户当前剪贴板
- Windows UI Automation 未实现；iPhone Mirroring / 窗口级操作未做
