# tools/activator

Android 激活器：adb 激活代理、Shizuku、无线调试 pairing、远程开启无障碍、保活引导。状态：M14 骨架；M16 实现。

## wireless.py · 无线 ADB 激活器（经典 tcpip + Android 11+ 配对）

```bash
cd ~/phone-ctl
python3 tools/activator/wireless.py status          # 列出 USB/无线设备
python3 tools/activator/wireless.py ip R5CX00FAKE01  # 读取 wlan0 IP
python3 tools/activator/wireless.py enable R5CX00FAKE01 --port 5555
python3 tools/activator/wireless.py disable --usb   # 断无线并切回 USB
python3 tools/activator/wireless.py pair 192.168.1.23:37000 123456  # 无线调试配对码
```

- `enable`：`ip addr show wlan0` 取 IP → `adb -s SERIAL tcpip PORT` → `adb connect IP:PORT` → 校验 `adb devices` 中 `IP:PORT device`；
- `disable --usb`：`adb -s IP:PORT usb`（切回 USB 监听）+ `adb disconnect IP:PORT`；
- `pair`：封装 `adb pair host:port code`（配对端口不是调试端口）；
- 注意：`adb tcpip` 会重启 adbd，**会清掉 `adb reverse`**，切换后需重新 `adb reverse tcp:8840 tcp:8840`（Agent 自动重连）；
- 注意：部分机型（实测 Samsung SM-S931U / Android 15）重启 adbd 后会弹出「允许 USB 调试吗？」授权框，需要手点「始终允许」；未授权时 USB/无线均显示 `unauthorized`；
- 单测：`tests/test_wireless_activator.py` 4 个通过（IP 解析、enable 调用序列、无 WiFi IP 报错、disable --usb + pair 参数）；
- 真机状态（2026-12-22）：执行 `enable R5CX00FAKE01 --port 5555` 两次（含用户手机端点「允许」后重试）均在 `adb connect 192.168.1.23:5555` 返回 `failed to authenticate`，`adb devices` 显示 USB 与无线均 `unauthorized`（重启 adbd 触发 Samsung 授权框，手机端确认前不可用）→ **经典 tcpip 自动化在本机不可用**；已让工具在检测到 `authenticate/unauthorized` 时打印手机端授权/改用 `pair` 的引导；恢复 USB 授权后 Agent 重新在线（types=0x40000020）。建议后续验证走 Android 11+ 无线调试 + `pair HOST:PORT CODE` 路径（需在手机开发者选项开启无线调试）。
