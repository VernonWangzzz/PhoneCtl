# iOS 签名 / 脱机 / HID 诊断向导

`tools/ios-sign/wizard.py`：不依赖第三方库，调用 macOS 系统命令采集真实证据并给出 go/no-go 判定。

## 子命令

```bash
# 完整诊断（默认找当前 USB 连接的物理 iPhone / 默认 WDA 127.0.0.1:18110）
.venv/bin/python tools/ios-sign/wizard.py doctor
.venv/bin/python tools/ios-sign/wizard.py doctor --json
.venv/bin/python tools/ios-sign/wizard.py doctor --out /tmp/ios-doctor.md

# 指定设备 / WDA 地址
.venv/bin/python tools/ios-sign/wizard.py doctor --udid 00008030-001A2B3C4D5E001E --wda-url http://127.0.0.1:18110

# 列举 Xcode 描述文件（按剩余天数排序；标出是否包含当前设备）
.venv/bin/python tools/ios-sign/wizard.py profiles --udid 00008030-001A2B3C4D5E001E
.venv/bin/python tools/ios-sign/wizard.py certs

# 打印 WDA 重签命令（dry-run；加 --yes 真正执行 xcodebuild，可能需 Xcode 账号并重启 WDA）
.venv/bin/python tools/ios-sign/wizard.py renew --team ABCDE12345 --udid 00008030-001A2B3C4D5E001E
```

## doctor 采集内容

- 设备：`xcrun devicectl list devices --json-output`（物理/模拟、UDID、连接 `wired/wireless`、state、pairing、OS）+ `ideviceinfo`（ProductVersion 等）
- WDA：`GET <wda-url>/status`（ready/state/build/os/device_ip），并记录是否仅本机转发
- 网络：本机 `ipconfig getifaddr en0/en1`、设备 IP、同子网判断、TCP 探测 `<device_ip>:8100` 与 `:9100`（open/refused/timeout）
- 已装应用：`xcrun devicectl device info apps --json-output`，筛出 WDA
- WDA 内嵌描述文件：`security cms -D -i` 解码 `embedded.mobileprovision`，输出团队/App ID/到期剩余天数/是否包含当前设备/get-task-allow/设备数
- 签名身份：`security find-identity -v -p codesigning` + 逐证书 `openssl x509` 到期时间（按 SHA-1 精确匹配，避免同名旧证书误判）
- HID：`ioreg -p IOUSB -l -w0` 匹配 ESP32/Espressif/CH340/CP210
- 判定：USB 路线 / 脱机路线 A / 签名复签 / HID 四维 go/no-go（脱机在 LAN 可达时仍标 PARTIAL，必须拔掉 USB 验证后才算 GO）

退出码：USB 与签名均 GO 时 0，否则 2（报告仍会打印）；`doctor --out` 支持 `.json` / `.md`。

`tests/test_ios_spike.py` 6 passed：身份/证书块解析、描述文件 plist 解析与剩余天数、devicectl/devicectl-apps/ideviceinfo 解析、本地 mock HTTP 的 WDA 状态、TCP 探测 open/closed、判定矩阵（USB/脱机/签名/ HID 各分支）、renew 命令与 Markdown 渲染。

## 限制（如实）

- 未实现真正的「一键自动重签/守护」循环：`renew` 只打印或执行现有 xcodebuild 命令（未做失败重试、定时 cron、通知）；WDA 描述文件当前为年签，没有 7 天个人签名/TrollStore/AltStore 流水线
- 脱机路线 A 尚未验证 USE_IP 重绑、本地网络权限、拔线 1h 保活/重启重连
- 未探测 iOS 无线调试（devicectl wireless tunnel）；未做无线配对引导
- HID 只做 USB 总线文本探测，未验证 BLE/OTG 或固件


