"""HID 设备配置与装配（PHONECTL_HID_DEVICES）。

配置形式（JSON，环境变量 PHONECTL_HID_DEVICES）：
  dict: {"<udid>": {"name": "...", "port": "/dev/cu.usbserial-x", "screen_w": 1170, "screen_h": 2532,
                     "capture": {"kind": "avf", "index": 0}}}
  list: [{"id": "<udid>", "name": "...", "port": "...", "capture": {"kind": "avf", "index": 0}}]

capture.kind: "avf"（OpenCV HDMI/采集卡）、"file"（path，无硬件联调）、"static"（测试）、"quicktime"（待 Phase 0 spike）
control: ble（默认）/ otg / coredevice / wincenter
pointer.mode: relative（BLE 默认）/ absolute（OTG/CoreDevice 优先）
未显式 capture 时默认 {"kind":"avf","index":0}。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable

from phonectl.config import Config
from phonectl.devices.capture import CaptureSource, FileCapture, StaticCapture
from phonectl.devices.drivers.base import DriverError
from phonectl.devices.drivers.hid import HidDriver
from phonectl.devices.hid_calibration import CalibrationStore, HidCalibration
from phonectl.devices.hid_transport import SerialHidTransport


def parse_hid_devices(raw: str | None) -> dict[str, dict[str, Any]]:
    if not raw or not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except Exception as exc:  # noqa: BLE001
        raise DriverError(f"PHONECTL_HID_DEVICES 不是合法 JSON: {exc}") from exc
    entries: list[tuple[str, dict[str, Any]]] = []
    if isinstance(data, dict):
        for did, val in data.items():
            if not isinstance(val, dict):
                raise DriverError(f"PHONECTL_HID_DEVICES[{did}] 必须是对象")
            entries.append((str(did), dict(val)))
    elif isinstance(data, list):
        for val in data:
            if not isinstance(val, dict):
                raise DriverError("PHONECTL_HID_DEVICES 列表项必须是对象")
            did = str(val.get("id") or "").strip()
            if not did:
                raise DriverError("PHONECTL_HID_DEVICES 列表项缺少 id")
            entries.append((did, dict(val)))
    else:
        raise DriverError("PHONECTL_HID_DEVICES 必须是对象或数组")
    out: dict[str, dict[str, Any]] = {}
    for did, val in entries:
        did = did.strip()
        if not did:
            raise DriverError("PHONECTL_HID_DEVICES 设备 id 不能为空")
        if did in out:
            raise DriverError(f"PHONECTL_HID_DEVICES 设备重复: {did}")
        control = str(val.get("control") or "ble").lower()
        if control not in ("ble", "otg", "coredevice", "wincenter"):
            raise DriverError(f"PHONECTL_HID_DEVICES[{did}] 不支持 control: {control}")
        port = str(val.get("port") or "").strip()
        base_url = str(val.get("base_url") or "http://127.0.0.1:8019").strip()
        if control in ("ble", "otg") and not port:
            raise DriverError(f"PHONECTL_HID_DEVICES[{did}] 缺少 port（ESP32 串口路径）")
        transport = val.get("transport") or {"kind": "serial"}
        if not isinstance(transport, dict):
            raise DriverError(f"PHONECTL_HID_DEVICES[{did}].transport 必须是对象")
        tk = str(transport.get("kind") or ("serial" if control in ("ble", "otg") else control)).lower()
        if tk not in ("serial", "coredevice", "wincenter_http"):
            raise DriverError(f"PHONECTL_HID_DEVICES[{did}] 不支持的 transport.kind: {tk}")
        try:
            baudrate = int(115200 if transport.get("baudrate") is None else transport["baudrate"])
        except Exception as exc:  # noqa: BLE001
            raise DriverError(f"PHONECTL_HID_DEVICES[{did}].transport.baudrate 非法") from exc
        if baudrate <= 0:
            raise DriverError(f"PHONECTL_HID_DEVICES[{did}].transport.baudrate 必须为正")
        pointer = val.get("pointer") or {"mode": "relative"}
        if not isinstance(pointer, dict):
            raise DriverError(f"PHONECTL_HID_DEVICES[{did}].pointer 必须是对象")
        pmode = str(pointer.get("mode") or "relative").lower()
        if pmode not in ("relative", "absolute"):
            raise DriverError(f"PHONECTL_HID_DEVICES[{did}] 不支持的 pointer.mode: {pmode}")
        try:
            settle_ms = int(pointer.get("settle_ms") or 0)
        except Exception as exc:  # noqa: BLE001
            raise DriverError(f"PHONECTL_HID_DEVICES[{did}].pointer.settle_ms 非法") from exc
        if settle_ms < 0:
            raise DriverError(f"PHONECTL_HID_DEVICES[{did}].pointer.settle_ms 不能为负")
        cap = val.get("capture")
        if cap is None:
            cap = {"kind": "avf", "index": 0}
        if not isinstance(cap, dict):
            raise DriverError(f"PHONECTL_HID_DEVICES[{did}].capture 必须是对象")
        sw = int(1170 if val.get("screen_w") is None else val["screen_w"])
        sh = int(2532 if val.get("screen_h") is None else val["screen_h"])
        if sw <= 0 or sh <= 0:
            raise DriverError(f"PHONECTL_HID_DEVICES[{did}] screen_w/screen_h 必须为正")
        out[did] = {
            "id": did,
            "name": str(val.get("name") or did),
            "control": control,
            "port": port,
            "base_url": base_url,
            "transport": {"kind": tk, "baudrate": baudrate},
            "pointer": {"mode": pmode, "settle_ms": settle_ms},
            "screen_w": sw,
            "screen_h": sh,
            "capture": dict(cap),
            "meta": val.get("meta") if isinstance(val.get("meta"), dict) else {},
        }
    return out


def _default_transport(port: str, baudrate: int = 115200) -> SerialHidTransport:
    return SerialHidTransport(port, baudrate=baudrate)


def _make_transport(entry: dict[str, Any], transport_factory: Callable[[str], Any] | None) -> Any:
    control = entry["control"]
    if transport_factory is not None:
        return transport_factory(entry.get("port") or entry["id"])
    if control in ("ble", "otg"):
        baud = int((entry.get("transport") or {}).get("baudrate", 115200))
        try:
            return _default_transport(entry["port"], baud)
        except TypeError:
            # 兼容测试/旧代码里只接受一个 port 参数的 _default_transport
            return _default_transport(entry["port"])
    if control == "coredevice":
        from phonectl.devices.coredevice_hid import CoreDeviceHidTransport

        cfg_tr = dict(entry.get("transport") or {})
        cfg_tr.setdefault("screen_w", entry.get("screen_w"))
        cfg_tr.setdefault("screen_h", entry.get("screen_h"))
        return CoreDeviceHidTransport(entry["id"], config=cfg_tr)
    if control == "wincenter":
        try:
            from phonectl.devices.wincenter_hid import WinCenterHidTransport
        except Exception as exc:  # noqa: BLE001
            raise DriverError(
                "control=wincenter 需要 Windows 中控 HTTP 适配器（可选，第三方中控）"
            ) from exc
        return WinCenterHidTransport(entry.get("base_url") or "http://127.0.0.1:8019")
    raise DriverError(f"未知 control: {control}")


def _default_capture(entry: dict[str, Any], udid: str) -> CaptureSource:
    cap = entry.get("capture") or {}
    kind = str(cap.get("kind") or "avf").lower()
    if kind in ("avf", "avfoundation", "hdmi", "opencv"):
        from phonectl.devices.capture_avf import OpenCvCapture

        return OpenCvCapture(int(cap.get("index") or 0))
    if kind == "file":
        path = str(cap.get("path") or "").strip()
        if not path:
            raise DriverError(f"HID 设备 {udid} 的 file capture 缺少 path")
        return FileCapture(path)
    if kind == "coredevice":
        from phonectl.devices.capture_coredevice import CoreDeviceCapture

        return CoreDeviceCapture(udid)
    if kind == "quicktime":
        raise DriverError("HID 采集 kind=quicktime 尚未实现（Phase 0 spike 后补；可先用 avf/file/coredevice）")
    if kind == "static":
        # 仅供测试：frame_b64 可选，默认空帧会失败
        import base64 as _b64

        raw = cap.get("frame_b64") or ""
        try:
            frame = _b64.b64decode(raw) if raw else b""
        except Exception as exc:  # noqa: BLE001
            raise DriverError(f"HID static capture frame_b64 解码失败: {exc}") from exc
        return StaticCapture(frame)
    raise DriverError(f"HID 设备 {udid} 不支持的 capture.kind: {kind}")


def _wda_configured_udid(cfg: Config) -> str:
    try:
        p = Path(cfg.iphone_use_state) / "config.json"
        return str(json.loads(p.read_text(encoding="utf-8")).get("udid") or "")
    except Exception:  # noqa: BLE001
        return ""


def build_hid_driver(
    cfg: Config,
    *,
    raw: str | None = None,
    transport_factory: Callable[[str], Any] | None = None,
    capture_factory: Callable[[dict[str, Any], str], CaptureSource] | None = None,
    calibration_store: CalibrationStore | None = None,
    ocr_fn: Callable[[bytes], str] | None = None,
) -> HidDriver | None:
    """按 PHONECTL_HID_DEVICES 构建 HidDriver；未配置返回 None（默认不改变现有行为）。"""
    if raw is None:
        raw = os.environ.get("PHONECTL_HID_DEVICES", "")
    entries = parse_hid_devices(raw)
    if not entries:
        return None
    wda_udid = _wda_configured_udid(cfg)
    store = calibration_store or CalibrationStore(Path(cfg.data_root) / "hid")
    mk_cap = capture_factory or _default_capture
    driver = HidDriver(cfg, calibration_store=store, ocr_fn=ocr_fn)
    for did, entry in entries.items():
        if wda_udid and did == wda_udid:
            raise DriverError(
                f"设备 {did} 已配置为 iPhone Use/WDA 会话，禁止同时启用 HID（driver=wda|hid 二选一）"
            )
        tr = _make_transport(entry, transport_factory)
        cap = mk_cap(entry, did)
        if store.load(did) is None:
            # 首次无校准：按配置分辨率建恒等校准，保证能出画面/操作；精确指针需 phonectl hid calib
            store.save(did, HidCalibration(screen_w=entry["screen_w"], screen_h=entry["screen_h"]))
        driver.register_device(did, transport=tr, capture=cap, name=entry["name"],
                               meta={"hid": True, "tree": False, "control": entry["control"],
                                     "pointer": entry["pointer"]["mode"],
                                     "serial": entry["port"], **entry["meta"]})
    return driver
