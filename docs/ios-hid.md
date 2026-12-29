# iOS HID / CoreDevice 控制与采集

不需要 WDA 签名的 iOS 控制与画面采集路线，包含两种控制方式：

- **CoreDevice（`control=coredevice`）**：通过 `pymobiledevice3` 的 CoreDevice HID 发送 tap/swipe/按键（无节点树）；需要 Apple Developer Disk Image 与设备信任。
- **BLE / OTG HID（`control=ble|otg`）**：通过 ESP32-S3 板卡做 HID 键盘/鼠标（固件见 `firmware/esp32-hid/`，目前仅 host 协议测试与模拟器，未上板验证）。
- 画面采集：`avf`（OpenCV/采集卡）、`coredevice`（`screen-capture screenshot`）、`file`（本地图片）、`static`（测试帧）。

## 模块

| 文件 | 作用 |
|---|---|
| `phonectl/devices/drivers/hid.py` | `HidDriver`：截图/OCR observe（无节点树）/tap/swipe/type_text/press/screen_size/repair |
| `phonectl/devices/drivers/coredevice.py` | `CoreDeviceDriver`（fallback）：USB iPhone 自动兜底（CoreDevice 截图 + HID 控制） |
| `phonectl/devices/coredevice_hid.py` | `CoreDeviceHidTransport`：CoreDevice HID（status/tap/swipe/button/type_text 等） |
| `phonectl/devices/capture_coredevice.py` | `CoreDeviceCapture`：CoreDevice 截图 → JPEG |
| `phonectl/devices/hid_transport.py` | `SerialHidTransport`：USB 串口 JSON-line 传输（BLE/OTG 板卡） |
| `phonectl/devices/hid_pointer.py` | 相对指针校准与导航（`fit_linear` / `PointerNavigator`） |
| `phonectl/devices/hid_calibration.py` | 校准参数持久化（`data_root/hid/<udid>.json`） |
| `phonectl/devices/capture.py` | `CaptureSource` 协议、`StaticCapture`、图片校验 |
| `phonectl/devices/hid_doctor.py` | `phonectl hid doctor` 诊断（串口/采集/冲突） |
| `phonectl/devices/wincenter_hid.py` | 可选 Windows 中控 HTTP 适配器（实验，非默认） |
| `tools/hid-firmware-sim.py` | 无硬件固件模拟器（pty/stdio） |
| `tools/hid-smoke.py` | HID 冒烟脚本（默认只读，`--allow-actions` 才做导航） |
| `firmware/esp32-hid/` | ESP32 BLE/USB HID 固件骨架与协议单测 |

## 配置

设置 `PHONECTL_HID_DEVICES`（JSON）后会自动装配 `HidDriver`；未设置时默认只走 WDA / CoreDevice 兜底。与 iPhone-use/WDA 配置的 UDID 冲突时会报错。

```bash
export PHONECTL_HID_DEVICES='{
  "00008030-002F6A7B8C9D002E": {
    "name": "iPhone-12",
    "control": "ble",
    "port": "/dev/cu.usbserial-110",
    "transport": {"kind": "serial", "baudrate": 115200},
    "pointer": {"mode": "relative", "settle_ms": 0},
    "screen_w": 1170,
    "screen_h": 2532,
    "capture": {"kind": "avf", "index": 1}
  }
}'
```

- `control`：`ble`（默认）/`otg`（需 `port`） / `coredevice`（无需 port，依赖 `pymobiledevice3` extra `ios-hid`）/`wincenter`（Windows 中控实验）。
- `pointer.mode`：`relative`（BLE 默认，辅助触控指针）/`absolute`（OTG/CoreDevice 优先）。
- `capture.kind`：`avf`（采集卡，`index`）、`coredevice`、`file`（`path`）、`static`（`frame_b64`）；`quicktime` 未实现。
- 依赖：`pip install -e ".[hid]"`（pyserial，BLE/OTG）；CoreDevice 用 `pip install -e ".[ios-hid]"`（pymobiledevice3）。

## CLI

```bash
phonectl hid status [--json]
phonectl hid doctor [--device <udid>] [--json]
phonectl hid calib --device <udid> --screen-w 1170 --screen-h 2532 \
  [--offset-x 0 --offset-y 0 --scale-x 1 --scale-y 1] [--click-settle-ms 30] [--json]
phonectl hid calib --device <udid> --samples samples.json --screen-w ... --screen-h ...
phonectl hid test [--device <udid>] [--tap 0.5,0.5] [--pixel] [--shot out.jpg] [--json]
python3 tools/hid-smoke.py --device <udid> [--json] [--shot out.jpg] [--allow-actions]
```

样本文件格式：`[[target_x, target_y, observed_x, observed_y], ...]`（归一化 0..1）。

## 限制

- HID 路线无节点树：文字定位依赖 OCR / 模板 / 找色；`launch(bundle)` 不支持；`type @field` 等节点操作会明确报错。
- BLE/OTG 板卡固件只做了 host 侧协议测试与模拟器，未在真实板卡上验证；`quicktime` 采集未实现。
- CoreDevice 的 `type_text` 需要 iOS 27+（`universal-hid-service`）；iOS 26 会返回 `coredevice_type_unsupported`；`clipboard` 未实现。
- CoreDevice 每次 tap/swipe/type 起子进程，延迟高于 WDA；首次 OCR 冷启动较慢。
- Windows 中控适配器依赖第三方闭源中控，不作为默认路线，也不在 CI 中验证。
