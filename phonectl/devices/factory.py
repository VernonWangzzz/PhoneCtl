"""默认驱动装配：iOS(WDA) + Android(ADB，若装了 adb) + Web(CDP，若设置 PHONECTL_WEB_CDP_URL)。"""
from __future__ import annotations

import os
import shutil

from phonectl.config import Config
from phonectl.devices.drivers.adb import AdbDriver
from phonectl.devices.drivers.composite import CompositeDriver
from phonectl.devices.drivers.coredevice import CoreDeviceDriver
from phonectl.devices.drivers.wda import MultiWdaDriver, WdaDriver  # noqa: F401


def default_drivers(cfg: Config) -> list:
    drivers: list = [MultiWdaDriver(cfg), CoreDeviceDriver(cfg)]
    if shutil.which("adb"):
        drivers.append(AdbDriver(cfg))
    if os.environ.get("PHONECTL_WEB_CDP_URL"):
        from phonectl.devices.drivers.web import WebCdpDriver

        drivers.append(WebCdpDriver())
    if os.environ.get("PHONECTL_PC_DRIVER") in ("1", "true", "yes"):
        from phonectl.devices.drivers.pc import PcDriver

        drivers.append(PcDriver())
    if os.environ.get("PHONECTL_HID_DEVICES", "").strip():
        from phonectl.devices.hid_factory import build_hid_driver

        hid = build_hid_driver(cfg)
        if hid is not None:
            drivers.append(hid)
    return drivers


def default_driver(cfg: Config):
    drivers = default_drivers(cfg)
    return drivers[0] if len(drivers) == 1 else CompositeDriver(drivers)
