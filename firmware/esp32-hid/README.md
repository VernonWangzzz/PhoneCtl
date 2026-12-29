# firmware/esp32-hid

ESP32-S3 HID 固件：BLE HID（NimBLE，Apache-2.0）+ OTG/USB-HID（TinyUSB，MIT）双模；键盘/鼠标/绝对坐标校准/文本输入/配对/断线重连。

参考：`ghbhiee/iphone-hil`（MIT，iOS 指针校准）。状态：M14 骨架；M16（Android）与 M19（iOS）实现。

## 串口 JSON 协议（2026-12-24 Phase 1 契约）

- 物理层：USB 串口 115200 8N1，一行一个 UTF-8 JSON；`tools/hid-firmware-sim.py` 可在无硬件时模拟（`--stdio` 用于测试，默认创建 pty 并打印 `{"port": "..."}`）。
- host → board：

| cmd | 字段 | 说明 |
|---|---|---|
| `status` | — | 返回 `{"ok":true,"firmware":"esp32-hid","version":"0.1"}` |
| `session` | `op:"start"|"stop"` | 建立/释放 BLE HID 会话（可忽略但返回 ok） |
| `tap` | `x:int,y:int,ms?:int` | 点击设备像素坐标（固件按 `screen_w/screen_h` 映射到 HID 0..32767） |
| `swipe` | `x1,y1,x2,y2:int,ms:int` | 起点滑到终点 |
| `touch` | `action:"down"|"move"|"up",x:int,y:int` | 手动按下/移动/抬起 |
| `key` | `system:"home"|"volumeup"|"volumedown"|"mute"|"lock"` 或 `mods:["gui"],code:"v"` | 系统键/组合键 |
| `text` | `text:str` | ASCII 键盘逐键输入 |
| `clipboard` | `op:"paste",text:str` | 非 ASCII 输入走剪贴板粘贴；不支持返回 `{"ok":false,"error":"clipboard_unsupported"}`（不静默丢字） |

- `{"cmd":"config","screen_w":1170,"screen_h":2532,"rotation":0,"pointer":"relative|absolute","click_settle_ms":0}` → `{"ok":true}`（设置屏幕/指针模式/点击 settle）
- `{"cmd":"move","dx":int,"dy":int}` → `{"ok":true,"pos":[x,y]}`（相对鼠标指针移动，pos 可省略由主机死推算）
- `{"cmd":"click"}` → `{"ok":true}`（当前指针位置点击）

- board → host：`{"ok":true}` 或 `{"ok":false,"error":"..."}`；非 `{`/`[` 开头的调试行会被 host 忽略。
- `status` 响应字段（2026-12-24 扩展）：`ok, firmware, version, mode(ble|otg|coredevice|wincenter), pointer(relative|absolute), connected, screen_w, screen_h, rotation`。
- 坐标：phone-ctl 发设备像素（iPhone 12 默认 1170×2532，经 `phonectl hid calib` 设置）；固件做像素 → HID 报告映射。若走辅助触控相对指针，固件需做绝对→相对与加速度补偿（Phase 0 真机确认绝对触屏报告是否可用）。
- 参考固件：`ghbhiee/iphone-hil`、`hanxmone-ai/esp32-phone-automation`以及其它 ESP32 BLE HID 开源实现（Report ID=3，0–32767）。
- Phase 0 到场后确认：iOS 26.2.1 绝对/相对坐标、点击耗时、clipboard 是否支持、`status` 补 `ble_connected`。


## 共享协议实现（2026-12-24）

- `firmware/esp32-hid/common/hid_protocol.h`：无第三方依赖的 C++11 JSON-line 解析/校验（支持 `status/session/config/tap/swipe/touch/move/click/key/text/clipboard`，字符串转义与 `\uXXXX`，未知字段忽略，类型不匹配/缺字段报错），以及 `json_escape/ack_ok/ack_error`；BLE/OTG 固件共用同一份协议实现。
- Host 单测：`firmware/esp32-hid/host_test/test_protocol.cpp`（`tests/test_firmware_protocol.py` 用系统 c++/clang++ 编译运行，无硬件可测；无编译器则 skip）。
- 覆盖：合法命令解析、文本中文/转义、mods 数组、未知字段向前兼容、嵌套对象跳过、类型不匹配/截断 JSON/尾随数据拒绝、全部校验失败分支（缺 x/y、缺 swipe 坐标、坏 rotation/pointer/click_settle_ms、key 缺 system/code、未知 cmd 等）。
- `firmware/esp32-hid/common/hid_device.h`：`HidDevice` 命令分发核心 + `HidBackend` 抽象接口（tap/swipe/move/click/touch/key_system/key_char/text/clipboard/mode/connected）；统一处理 `status/session/config` 状态（screen_w/h、rotation、pointer、click_settle_ms、session_active）与校验/错误 JSON；BLE/OTG 固件只需实现约 10 个方法的 `HidBackend` 适配器。
- Host 单测：`firmware/esp32-hid/host_test/test_device.cpp`（FakeBackend 验证 status/config/session 与全部命令路由、校验错误不调用 backend、backend 失败传播、connected 状态）。
- `common/line_reader.h`：串口行缓冲（`\r`/`\n`/`\r\n` 切分、空行忽略、8192 超长行丢弃并返回 `line_too_long`），host 单测覆盖。
- PlatformIO 骨架：`ble/`（`BleHidBackend` 桩，`mode=ble`）与 `otg/`（`OtgHidBackend` 桩，`mode=otg`）的 `platformio.ini` + `src/main.cpp` 串口主循环（基于 `HidDevice`/`LineReader`）；**两个 backend 方法目前全部返回 false（`backend_failed`），仅骨架，尚未用 PlatformIO 编译/烧录**；宿主机 `c++ -fsyntax-only` 对 backend 桩源通过（`tests/test_firmware_protocol.py` 自动检查）。
- 仍未做：BLE(NimBLE) 与 OTG(TinyUSB) 的真实 HID 发送层与 PlatformIO 硬件构建/烧录（等 ESP32-S3 到货）。
