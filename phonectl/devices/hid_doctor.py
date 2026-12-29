"""phonectl hid doctor：检查 HID 配置、串口/固件状态、校准、采集与 WDA 冲突。"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable

from phonectl.config import Config
from phonectl.devices.drivers.base import DriverError
from phonectl.devices.hid_calibration import CalibrationStore
from phonectl.devices.hid_factory import parse_hid_devices
from phonectl.devices.hid_transport import SerialHidTransport


def _wda_udid(cfg: Config) -> str:
    try:
        import json

        p = Path(cfg.iphone_use_state) / "config.json"
        return str(json.loads(p.read_text(encoding="utf-8")).get("udid") or "")
    except Exception:  # noqa: BLE001
        return ""


def _default_transport_factory(entry: dict[str, Any]) -> Any:
    control = entry.get("control") or "ble"
    if control in ("ble", "otg"):
        baud = int((entry.get("transport") or {}).get("baudrate", 115200))
        return SerialHidTransport(entry["port"], baudrate=baud)
    if control == "wincenter":
        from phonectl.devices.wincenter_hid import WinCenterHidTransport

        return WinCenterHidTransport(entry.get("base_url") or "http://127.0.0.1:8019")
    if control == "coredevice":
        from phonectl.devices.coredevice_hid import CoreDeviceHidTransport

        return CoreDeviceHidTransport(entry["id"], config=entry.get("transport") or {})
    return None


def run_doctor(
    cfg: Config,
    *,
    device_id: str | None = None,
    raw: str | None = None,
    transport_factory: Callable[[dict[str, Any]], Any] | None = None,
    capture_probe: Callable[[dict[str, Any], str], tuple[bool, str]] | None = None,
    calibration_store: CalibrationStore | None = None,
) -> dict[str, Any]:
    """返回 {ok, summary, devices:[{id, ok, checks:[{name, ok, detail}], suggestions}]}。

    仅做检查：会打开串口发 `status` 与抓 1 帧采集，不发送点击/输入等动作。
    """
    if raw is None:
        raw = os.environ.get("PHONECTL_HID_DEVICES", "")
    report: dict[str, Any] = {"ok": True, "summary": "", "devices": []}
    try:
        entries = parse_hid_devices(raw)
    except DriverError as exc:
        report = {"ok": False, "summary": str(exc),
                  "devices": [], "error": str(exc)}
        return report
    if not entries:
        report["ok"] = False
        report["summary"] = "未配置 PHONECTL_HID_DEVICES"
        return report
    if device_id:
        if device_id not in entries:
            report["ok"] = False
            report["summary"] = f"设备不在 PHONECTL_HID_DEVICES: {device_id}"
            return report
        entries = {device_id: entries[device_id]}
    store = calibration_store or CalibrationStore(Path(cfg.data_root) / "hid")
    mk_tr = transport_factory or _default_transport_factory
    wda_udid = _wda_udid(cfg)
    if capture_probe is None:
        from phonectl.devices.hid_factory import _default_capture

        def _default_probe(entry: dict[str, Any], did: str) -> tuple[bool, str]:
            cap = None
            try:
                cap = _default_capture(entry, did)
                raw_frame = cap.frame_jpeg(quality=30)
                return True, f"bytes={len(raw_frame)}"
            except Exception as exc:  # noqa: BLE001
                return False, f"{type(exc).__name__}: {exc}"
            finally:
                if cap is not None:
                    try:
                        cap.close()
                    except Exception:  # noqa: BLE001
                        pass

        capture_probe = _default_probe

    for did, entry in entries.items():
        checks: list[dict[str, Any]] = []
        suggestions: list[str] = []

        def add(name: str, ok: bool, detail: str = "") -> None:
            checks.append({"name": name, "ok": bool(ok), "detail": detail})

        # 1) WDA 冲突
        if wda_udid and did == wda_udid:
            add("wda_conflict", False, f"设备 {did} 同时是 WDA 配置的 udid（driver=wda|hid 二选一）")
            suggestions.append("从 PHONECTL_HID_DEVICES 移除该设备或改用其它设备做 HID")
        else:
            add("wda_conflict", True, "无冲突")

        control = entry.get("control") or "ble"
        # 2) 模式能力
        if control == "coredevice":
            add("control", True,
                "control=coredevice（experimental；pymobiledevice3 CoreDevice HID，iOS 17+；"
                "status/screenshot/tap/swipe 已实测 iOS 26.2.1，type_text 需 iOS 27+）")
            suggestions.append("type_text（virtual keyboard）需 iOS 27+；iOS 26.2.1 文字输入改用 BLE/OTG 或其它方式")
        elif control == "wincenter":
            add("control", True, "control=wincenter（experimental：需 Windows 中控 + 账号/USB HID 授权）")
        else:
            add("control", True, f"control={control} pointer={(entry.get('pointer') or {}).get('mode')}")

        # 3) 串口/固件状态
        tr = None
        try:
            tr = mk_tr(entry)
            if tr is None:
                add("transport", False, "未找到可用传输（需要 ble/otg 串口）")
            else:
                try:
                    res = tr.call({"cmd": "status"}, timeout=2.0)
                except TypeError:
                    res = tr.call({"cmd": "status"})
                if isinstance(res, dict) and res.get("ok"):
                    add("transport", True,
                        f"firmware={res.get('firmware') or '-'} version={res.get('version') or '-'} "
                        f"mode={res.get('mode') or '-'} pointer={res.get('pointer') or '-'} "
                        f"connected={res.get('connected', '?')}")
                    if res.get("connected") is False:
                        add("connected", False, "板卡报告 active 连接为 false（BLE/USB 未连手机）")
                        suggestions.append("检查 iPhone 蓝牙配对/辅助触控或 OTG 转接器")
                else:
                    err = res.get("error") if isinstance(res, dict) else "bad_response"
                    add("transport", False, f"status 失败: {err}")
                    suggestions.append(f"检查串口 {entry.get('port')} 是否插好、是否有权限、固件是否运行")
        except Exception as exc:  # noqa: BLE001
            add("transport", False, f"{type(exc).__name__}: {exc}")
            suggestions.append(f"检查串口 {entry.get('port')} 是否插好、是否安装 pyserial (`pip install '.[hid]'`)")
        finally:
            if tr is not None:
                try:
                    tr.close()
                except Exception:  # noqa: BLE001
                    pass

        # 4) 校准
        try:
            cal = store.load(did)
            if cal is None:
                add("calibration", False, "未校准（首次构建会用配置分辨率建恒等校准；精确指针需 hid calib）")
                suggestions.append(f"运行 phonectl hid calib --device {did} --screen-w ... --screen-h ...")
            else:
                add("calibration", True,
                    f"{cal.screen_w}x{cal.screen_h} scale=({cal.scale_x},{cal.scale_y}) "
                    f"offset=({cal.offset_x},{cal.offset_y})")
        except DriverError as exc:
            add("calibration", False, str(exc))
            suggestions.append("校准文件损坏，重新运行 phonectl hid calib")

        # 5) 采集源探测 1 帧
        try:
            ok_cap, detail = capture_probe(entry, did)
        except Exception as exc:  # noqa: BLE001
            ok_cap, detail = False, f"{type(exc).__name__}: {exc}"
        add("capture", ok_cap, detail)
        if not ok_cap:
            suggestions.append("检查 capture.kind：avf 采集卡是否接好/无信号；file path 是否存在；quicktime 尚未实现")
        ok_dev = all(c["ok"] for c in checks)
        report["devices"].append({"id": did, "name": entry.get("name"), "control": control,
                                  "ok": ok_dev, "checks": checks, "suggestions": suggestions})
        if not ok_dev:
            report["ok"] = False
    ok_count = sum(1 for d in report["devices"] if d["ok"])
    report["summary"] = f"{ok_count}/{len(report['devices'])} 台设备检查通过"
    return report
