# Android 支持（AdbDriver）

与 iOS 共用同一套 `Driver` 接口、感知降级链、流程引擎和证据格式；流程文件可以不改直接跑在安卓真机上。

## 使用前准备

| 依赖 | 说明 |
|---|---|
| `adb`（Android platform-tools）在 PATH | 没装时 `phonectl devices` 只显示 iOS 设备 |
| 手机：开发者选项 → USB 调试，授权本机 | `adb devices -l` 状态为 `device` |
| 中文输入（可选） | 装 [ADBKeyboard](https://github.com/senzhk/ADBKeyBoard) 并设为当前输入法；否则只支持 ASCII（`input text`） |

## 能力映射

| 操作 | 实现 |
|---|---|
| 列设备 | `adb devices -l`（`unauthorized/offline` 标为 offline） |
| 读屏幕 | `adb exec-out uiautomator dump /dev/tty` → 解析 XML（text/content-desc/class/bounds） |
| 截图 | `adb exec-out screencap -p` |
| 点按 | `adb shell input tap x y`（流程里是归一化坐标，按 `wm size` 换算） |
| 滑动 | `adb shell input swipe x1 y1 x2 y2 duration_ms` |
| 输入 | ASCII → `input text`（空格转 `%s`）；非 ASCII → `am broadcast -a ADB_INPUT_B64 --es msg <base64>`（ADBKeyboard） |
| Home/Back | `input keyevent KEYCODE_HOME / KEYCODE_BACK` |
| 启动 App | `monkey -p <bundle> -c android.intent.category.LAUNCHER 1` |

## 用法

```bash
.venv/bin/python -m phonectl devices                    # 会同时列出 iOS 与 Android
.venv/bin/python -m phonectl observe --device <serial>
.venv/bin/python -m phonectl find "关于手机" --device <serial>
.venv/bin/python -m phonectl run --flow android-settings --device <serial>
.venv/bin/python -m phonectl fanout --flow android-settings --devices <serial1> <serial2>
```

## 快速画面流（scrcpy-server → ffmpeg → JPEG，参考开源 scrcpy 做法）

- 问题：`adb exec-out screencap` 每帧要传 ~10MB 且受设备 GPU 回读限制（raw→JPEG 最快 ~0.58s/帧 ≈1.2-1.4fps）；`screenrecord` 是变帧率且编码器会扣住尾部帧、静态时完全不出帧，长动画后半段容易停顿/丢帧。
- 方案（默认后端 **scrcpy**）：`phonectl/devices/scrcpy_stream.py` 的 `ScrcpyMjpegStream`
  - 自动下载官方 `scrcpy-server-v5.1`（校验 SHA256）到 data_root；`PHONECTL_SCRCPY_SERVER` 可指定本地 jar，`PHONECTL_SCRCPY_AUTODOWNLOAD=0` 禁止自动下载。
  - 每设备随机 `scid`（必须 < 0x80000000 的 32 位有符号十六进制，否则 Java `Integer.parseInt(hex)` 报 NumberFormatException）+ 独立端口：`adb forward tcp:<port> localabstract:scrcpy_<scid>`；服务端参数 `tunnel_forward=true audio=false control=false cleanup=false raw_stream=true max_size=<长边，如1170> max_fps=15 video_bit_rate=4000000`，`raw_stream=true` 直接输出纯 H.264 Annex-B。
  - 为什么用 scrcpy（开源做法，`SurfaceEncoder.java` + 官方开发者文档）：MediaCodec 设置 `KEY_REPEAT_PREVIOUS_FRAME_AFTER=100ms`、`KEY_LATENCY=1`，官方文档指出这解决「屏幕静止时启动不发帧」和「快速运动后最后一帧质量差/尾帧卡住」；重复帧让连接后始终有帧可读。
  - 连接细节：`adb forward` 在服务端未 ready 时会 accept 后立刻 EOF，必须收到第一块 H.264 数据才算连上（6s 超时），否则会空转重连。
- ffmpeg 管道（`adb_stream.py` 里的共享常量 `FFMPEG_IN_ARGS` / `FFMPEG_OUT_ARGS`，scrcpy 与 screenrecord 两个后端共用）：
  `ffmpeg -hide_banner -loglevel error -probesize 32 -analyzeduration 0 -threads 1 -f h264 -i pipe:0 -fps_mode passthrough -vf "scale=out_range=full,format=yuvj420p" -strict -1 -q:v 4 -flush_packets 1 -f mjpeg pipe:1`
  - `-probesize 32 -analyzeduration 0`：默认 analyzeduration=5s 会让实时裸 H264 管道先缓冲几百 KB（低码率流实测延迟 1.5-2.8s）才吐帧。
  - `-threads 1`：默认解码器帧级多线程会排队 8-16 帧才吐（10-15fps 重复帧下 ≈0.8s 延迟）。
  - `-fps_mode passthrough`：不做 CFR 重采样，避免扣住/丢掉 VFR 尾帧。
  - `out_range=full,format=yuvj420p`：H264 limited range 直接编 MJPEG 会把白 252 压成 233（画面发灰发暗），显式转 full range。
- `AdbDriver.screenshot_jpeg`：流有帧就只用流帧（重复帧/旧帧即静止画面，不按年龄过期）；只在「流从未出帧（首帧）或流报错」时回退 raw `screencap`（按流 `seq` 缓存、同样缩到 540 宽避免清晰度跳变）。**活动期间绝不再抓 raw**：一次 10MB screencap 会抢同一条 adb 通道/设备 GPU，压制编码器导致「前半快、后半慢」并新旧帧来回跳。
- `PHONECTL_ANDROID_STREAM_BACKEND=screenrecord` 可切回旧后端 `AdbMjpegStream`（`adb exec-out screenrecord --output-format=h264 --size 540x1170 --bit-rate 4M --time-limit 170 -` 经同一套 ffmpeg 参数）；scrcpy 不可用（缺 jar/推送失败）时自动回退。`PHONECTL_ANDROID_STREAM=0` 关闭流（回退 raw），`PHONECTL_ANDROID_STREAM_BITRATE` 默认 4M。
- 真机实测（2026-12-22，SM S931U / Android 15，设置页长距离 fling，走 HTTP 设备墙流）：首帧请求后 **1.08s**（scrcpy-server 启动 + 首帧编码）；滑动命令注入结束 → 首帧内容变化 **0.11s**；动画帧间隔 **0.06–0.07s 连续（≈14–16fps）**；流末帧与真实屏幕灰度差 **1.08**；白场 p50 **253**（raw 截图 252，修复前 233）；帧 540×1170 / ~18-53KB。静态画面靠 scrcpy 重复帧保活（`FramePump` 只在字节变化时推送）。
- 设备墙推流：`FramePump` 按 `PHONECTL_STREAM_FPS`（默认 15）采样 + 同帧去重；`GET /debug/pumps` 可看每个 pump 的 interval/frames/version/subs/error。

## 双机并发

同时插上 iPhone 与 Android（或两台安卓）后，一条命令按平台各跑自己的流程：

```bash
# profiles/multi.json 里放了 ios-settings 与 android-settings 两条无害流程
phonectl fanout --flow-map ios=ios-settings,android=android-settings --flows profiles/multi.json
```

- `--flow-map` 按设备 `platform`（ios/android）取流程；缺省回落到 `--flow`。
- 设备状态新增 `locked`：iPhone 锁屏时驱动不会重启 WDA（重启也没用），Web 设备墙会显示「已锁屏（请解锁并保持亮屏）」；解锁后点「刷新」自动恢复。
- 真机实测（2026-12-21）：仅 iPhone 在线时 `--flow-map ios=ios-settings` 通过（`runs/20261221-185614-ios-settings-757b43`）。
- **双机真机并发（2026-12-22，iPhone 16 Pro + SM S931U 同时在 USB）**：`phonectl fanout --flow-map ios=ios-settings,android=android-settings --flows profiles/multi.json` → 两台同一秒起跑（10:35:28）均 ✔：iOS `20261222-103528-ios-settings-6035c1`（10:35:42 完成）、Android `20261222-103528-android-home-5af37c`（10:35:49 完成）；HTTP `POST /groups/adhoc/actions` 同步 tap → `{"total":2,"ok":2,"failed":0}`；两台 MJPEG 流并发各收到 2 帧（200）。两步流已做成幂等/状态容忍：
  - `ios-settings`：`launch → click_text 设置（回设置根页，on_error continue）→ wait 飞行模式 → tap 无线局域网 → expect 接入无线局域网`，任意子页/根页都能通过。
  - `android-settings`：`launch → click_text 向上导航（timeout 3, on_error continue）→ wait 关于手机 → observe → click_text 关于手机 → observe → back`；停在子页/根页时跳过返回点按，最终 observe 仍通过。

## 已知限制

- `uiautomator dump` 有 1–2 秒开销，`wait` 轮询会慢；高频循环建议用 `sleep` + 单次 `observe`。
- WebView/游戏等自绘界面节点树为空 → 自动落到 OCR/模板找图（`click_text` / `click_image`）。
- 未实现多设备并行的 HD 投屏流；Web 设备墙的截图是轮询 `screencap`。
- 未适配鸿蒙（无设备，v1 不做）。

## 测试

`tests/test_adb.py` 用假 `adb` shell 脚本覆盖：设备列表（ready/offline）、`wm size`、uiautomator XML 解析、截图、tap/swipe 归一化、ASCII/中文输入、keyevent、monkey、同一 flow 在 Android 上跑通；不需要真机。
