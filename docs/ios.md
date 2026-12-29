# iOS 真机（WDA / iPhone Use）

iOS 驱动复用 [iPhone-use](https://github.com/zhongerxin/iPhone-use)（MIT，默认放在 `~/iPhone-use`，可用 `IPHONE_USE_DIR` 指定）的 WDA MCP server，通过 `WDA` 连接 USB 真机；
流程引擎、感知链、证据格式与 Android 完全一致。

## 使用前准备

| 依赖 | 说明 |
|---|---|
| `~/iPhone-use` + 完整版 Xcode + 已登录 Apple ID | WDA 首次编译/签名；`IPHONE_USE_DIR` 可改路径 |
| iPhone：USB 连接、**屏幕解锁并保持亮屏** | 锁屏时 xcodebuild 会报 `Timed out while enabling automation mode` |
| 设置 → 开发者 → **启用 UI 自动化** 打开 | iOS 17+ 必须有；否则 WDA 测试 runner 初始化失败 |
| iPhone Use 已配置过设备（`config.json` 有 udid/team_id） | 未配置时 `phonectl repair` 会提示先按 iPhone Use 的 setup 流程配置 |
| RN debug 包需要 Metro | 见下文「RN debug 包」；需显式设 `PHONECTL_METRO_BUNDLES` 声明 bundle、`PHONECTL_APP_REPO` 指向 RN 工程 |

## 常用命令

```bash
.venv/bin/python -m phonectl devices                 # 列出 USB 上可用真机（含 Android）
.venv/bin/python -m phonectl repair                  # WDA 未就绪/签名过期时：start + ready 一次（自动重签可达 6h 冷却一次）
.venv/bin/python -m phonectl repair --rebuild        # 强制重新签名构建 WDA（Apple ID 7 天过期）
.venv/bin/python -m phonectl --device <udid> observe
.venv/bin/python -m phonectl run --flow ios-settings --flows profiles/ios-settings.json --device <udid>
```

## RN debug 包（Metro + `-RCT_jsLocation`）

RN debug 包直接 `launch_app` 只有空壳（白屏/旧 UI），必须带上 Metro 地址重启。该能力默认关闭
（`Config.metro_bundles` 默认为空）：显式设置 `PHONECTL_METRO_BUNDLES=com.example.rndebug`（逗号分隔多个）
和 `PHONECTL_APP_REPO=/path/to/rn-repo` 后，`WdaDriver.launch()` 对该 bundle 自动走这条路径：

1. `yarn start`（cwd = `PHONECTL_APP_REPO`；日志 `<data_root>/metro.log`），等 `http://127.0.0.1:8081/status` 返回 `packager-status:running`；
2. `xcrun devicectl device process launch --device <udid> --terminate-existing -- <bundle> -RCT_jsLocation <本机局域网IP>:8081`；
3. 等 8s 让 JS bundle 加载。

要求手机和 Mac 在同一局域网且可达（实测手机与 Mac 同网段可通，Metro 正常出 JS）。端口可用 `PHONECTL_METRO_PORT` 改（默认 8081）。

## 快速画面流（WDA MJPEG）

- 思路：WDA 自带 MJPEG 服务器监听设备 9100 端口，经 iPhone Use 的 `tooling/screen-stream.mjs`（appium-ios-device / usbmux）常驻读取，比逐帧 `pua_observe(screenshot)`（~0.45s/帧）快一个量级。
- 实现：`phonectl/devices/wda_stream.py`（`WdaMjpegStream` 帧切分/过期判断/断线重连；`configure_wda_mjpeg` 下发 WDA `mjpegServerFramerate/mjpegScalingFactor/mjpegServerScreenshotQuality` 预设）；`WdaDriver.screenshot_jpeg` 优先返回最新新鲜帧（≤2.5s），过期/断流回退常规截图（锁屏仍会抛 locked）。
- 画质预设 `PHONECTL_IOS_STREAM_QUALITY`（默认 `fast` = 30fps/35%/q15，实测源 ~19-23fps、帧 422×918、~60-100KB；另有 `turbo` 25%/q10、`sharp` 12fps/100%/q50、`default`）；服务器推流帧率 `PHONECTL_STREAM_FPS`（默认 10）。
- 实测（2026-12-22，iPhone 16 Pro）：首帧约 2.5s（配置 WDA + node/usbmux 起流一次性开销），随后稳定 ~8-10fps（0.11-0.13s/帧，之前 ≈2fps）；帧大小 ~62KB；`repair()` 会重置流并重新下发画质。

## 锁屏与恢复

iPhone 锁屏时 `ready` 返回 `phone_locked`：驱动置 `locked=True`、**不会**去重启 WDA（重启无用），
`phonectl devices` 显示 `locked`，HTTP 返回 `503 {"detail": "iPhone 已锁屏：请解锁并保持亮屏…"}`，
Web 设备墙显示「已锁屏（请解锁并保持亮屏）」并出现「我已解锁，重试」按钮（`POST /devices/{id}/repair`）。
解锁后下一次 `observe`/点「刷新」/点重试自动清掉 `locked` 回到 `ready` 并自动重连画面。
建议测试机 设置→显示与亮度→自动锁定→**永不**。

### 画面正常但显示 WDA 需修复

- 画面走的是 WDA 自带 MJPEG 流（设备 9100 端口），与 WDA 控制面（`setup status`/`ready`/session）是两条独立链路：控制面某次 `repair()`/`ensure_ready` 瞬时失败（或锁屏期间点了重试）会把 `needs_repair=True`，但 MJPEG 流仍正常出帧 → 画面正常、徽标却写「WDA 需修复」。
- 修复：① `WdaDriver.ensure_ready` 在 `_ready=True` 时若带陈旧的 `needs_repair` 会复核一次 `_try_ready()`，通过就清标记；② `repair()` 在 `setup start` 没成功但 WDA 实际仍 ready 时复核存活，不再误标；锁屏导致的修复失败不再标 `needs_repair`（只标 `locked`）；③ `CompositeDriver.device_flags()` + `DevicePool.refresh()` 按设备所属子驱动取状态，iOS 的 `needs_repair/locked` 不再串到 Android 卡片上（之前安卓也会显示「需修复（WDA）」）。

## WDA 自动重签

- `ensure_ready` 顺序：`setup status` → 必要时 `setup start` → `ready`；未就绪先重试一次 `setup start`；仍失败且未锁屏 → **自动 `setup build` 重新签名**（有 job_id 时轮询 `setup status` 至完成，上限 240s）→ `start` → `ready`。
- 冷却：`PHONECTL_WDA_REBUILD_COOLDOWN_S`（默认 21600s = 6h），冷却期内不重复自动 build。
- 留痕：`~/Library/Application Support/phone-ctl/repair.log`（`rebuild: setup build -> start` / `setup build -> {...}` / `rebuild ready|not ready`）。
- 手动强制重签：`phonectl repair --rebuild`；HTTP 可 `POST /devices/{id}/repair?rebuild=true`。
- **真机实测（2026-12-22，iPhone 16 Pro）**：`POST /devices/{id}/repair?rebuild=true` → 200 `ok:true`，**36.9s**：`setup stop`（停掉 owned start job）→ `setup build` job `2ca88d26…` succeeded（~20s）→ `start`+`ready`（~15s）→ 之后 `observe` 200 正常；`repair.log` 完整留痕。
- 注：iPhone Use 的 `setup build` 不接受 `wait_seconds`（会报 `wait_seconds is only supported for start/status`）；且存在运行中的 owned start job 时会拒绝 build（`An owned start job is already running…`），所以 `_rebuild` 先 `setup stop` 再 build 并轮询 `setup status job_id` 到 `succeeded/failed`。

## 双机并发

```bash
phonectl fanout --flow-map ios=ios-settings,android=android-settings --flows profiles/multi.json
```

真机实测：`runs/20261221-185614-ios-settings-757b43`（iPhone 上单端走 `--flow-map ios=…` 通过）。
**双机真机并发（2026-12-22，已实测）**：iPhone 16 Pro + SM S931U 同时 USB 在线 → `fanout --flow-map ios=ios-settings,android=android-settings` 两台同一秒起跑均 ✔（`runs/20261222-103528-ios-settings-6035c1` / `20261222-103528-android-home-5af37c`）；`POST /groups/adhoc/actions` 同步 tap 2/2 ok；两台 MJPEG 流并发 200。详见 `docs/android.md`。`ios-settings` 流程已改幂等：`click_text 设置` 回设置根页（on_error continue）替代 `back/back`，任意子页可恢复。逻辑测试见 `tests/test_broadcast.py::test_fanout_flow_map_by_platform`。

## 已知限制

- WDA 签名 7 天过期：`ensure_ready` 失败时自动 `setup build` 重签（6h 冷却，见 repair.log）；也可 `phonectl repair --rebuild` 强制重签。重签期间首次请求会多等几十秒~数分钟（构建）。
- 依赖 iPhone Use MCP（MIT）的接口；工具名映射集中在 `phonectl/devices/drivers/wda.py:TOOL_ALIAS`。
- **多 iPhone（2026-12-24 实现）**：`MultiWdaDriver` 为每台 USB iPhone 建独立 iPhone Use 会话（独立 state 目录在 `~/Library/Application Support/phone-ctl/iphone-use-devices/<udid>/`，复制签名配置 + 独立 `local_port` 18111+、独立 derived_data/usbmux 转发/PuaClient/MJPEG），设备墙可同时显示并分别操作，不再串台。
- 每台新 iPhone 首次使用需 WDA 能签到该设备：当前签名团队必须已注册该 UDID（或 `-allowProvisioningUpdates` 有权限自动注册）。**未注册会 build 失败**（`xcodebuild exited 65: Device ... is not registered to your team`），该设备显示 `needs_repair`，需团队管理员在 Apple Developer 后台注册 UDID 或换有权限的团队（个人免费团队/企业账号）。iPhone-use 仍为单 state 单设备，由 MultiWdaDriver 多实例组合实现多设备。
