# third_party/scrcpy

`scrcpy-server-v5.1` 是 [Genymobile/scrcpy](https://github.com/Genymobile/scrcpy) v5.1 的 Android 设备端服务端程序，
用来把屏幕 H.264 推给控制面（`phonectl/devices/scrcpy_stream.py` 以 `raw_stream=true` 直读裸 H.264）。

| 项 | 值 |
|---|---|
| 版本 | v5.1 |
| 文件 | `scrcpy-server-v5.1`（734514 字节） |
| 许可 | Apache-2.0（见 scrcpy 仓库 LICENSE） |
| 来源 | `https://github.com/Genymobile/scrcpy/releases/download/v5.1/scrcpy-server-v5.1` |
| SHA-256 | `7adb82c9634e015df3b34d7eef44a2a0fde4cd2a5d302a886e438e47f15c1739`（与 `scrcpy_stream.py:SCRCPY_SERVER_SHA256` 一致） |

## 为什么要入库

客户端要**离线可用**（不能首次投屏时去 GitHub 下载）。`ensure_server_file()` 的查找顺序：
`PHONECTL_SCRCPY_SERVER` → `data_root/scrcpy-server-v5.1` → **本目录 / 打包后的 `assets/scrcpy`（校验 sha256）**
→ 自动下载。打包时由 `packaging/desktop/build_app.py` 的 `--add-data` 带进 `_internal/assets/scrcpy`。

## 升级步骤

1. 下载新版本 `scrcpy-server-vX.Y` 到本目录，更新 `phonectl/devices/scrcpy_stream.py` 的
   `SCRCPY_VERSION` / `SCRCPY_SERVER_NAME` / `SCRCPY_SERVER_URL` / `SCRCPY_SERVER_SHA256`；
2. 同步本表与 `tests/test_scrcpy_bundle.py` 的断言；
3. 真机实测投屏（`GET /devices/{id}/stream` 首帧、滑动延迟）。
