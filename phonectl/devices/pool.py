"""设备池：一个设备同一时刻只允许一个 run（独占 lease）。同步实现 + 异步包装。"""
from __future__ import annotations

import asyncio
import threading
from dataclasses import dataclass
from typing import Any, Iterable

from phonectl.models import Device


class Busy(RuntimeError):
    pass


@dataclass
class Lease:
    device: Device
    run_id: str | None = None


class DevicePool:
    Busy = Busy

    def __init__(self, drivers: Iterable[Any]):
        self.drivers = list(drivers)
        self._devices: dict[str, Device] = {}
        self._driver_by_device: dict[str, Any] = {}
        self._busy: set[str] = set()
        self._lock = threading.RLock()

    def refresh(self) -> list[Device]:
        found: dict[str, tuple[Device, Any]] = {}
        for d in self.drivers:
            try:
                per_device = getattr(d, "device_flags", None)
                driver_needs_repair = bool(getattr(d, "needs_repair", False))
                driver_locked = bool(getattr(d, "locked", False))
                for dev in d.list_devices():
                    if callable(per_device):
                        needs_repair, locked = per_device(dev.id)
                    else:
                        needs_repair, locked = driver_needs_repair, driver_locked
                    if needs_repair:
                        dev.state = "needs_repair"
                    elif locked:
                        dev.state = "locked"
                    found[dev.id] = (dev, d)
            except Exception:  # noqa: BLE001
                continue
        with self._lock:
            for did, (dev, drv) in found.items():
                # busy 以真实 lease 集合 _busy 为准：驱动每次 list_devices 都返回新对象，
                # 若照抄上一份对象的 state，lease 释放后旧对象变 ready、池里新对象仍 busy → 永久「运行中」
                if did in self._busy:
                    dev.state = "busy"
                self._devices[did] = dev
                self._driver_by_device[did] = drv
            for did, dev in self._devices.items():
                if did not in found:
                    dev.state = "offline"
            return list(self._devices.values())

    def list_devices(self) -> list[Device]:
        with self._lock:
            return list(self._devices.values())

    def driver_for(self, device_id: str) -> Any:
        with self._lock:
            if device_id in self._driver_by_device:
                return self._driver_by_device[device_id]
        for d in self.drivers:
            try:
                if any(dev.id == device_id for dev in d.list_devices()):
                    with self._lock:
                        self._driver_by_device[device_id] = d
                    return d
            except Exception:  # noqa: BLE001
                continue
        raise KeyError(f"未知设备: {device_id}")

    def acquire_sync(self, device_id: str, run_id: str | None = None) -> Lease:
        with self._lock:
            if device_id in self._busy:
                raise Busy(f"设备 {device_id} 正忙")
            dev = self._devices.get(device_id)
            if dev is None:
                dev = Device(id=device_id, platform="ios", state="ready")
                self._devices[device_id] = dev
            self._busy.add(device_id)
            dev.state = "busy"
            return Lease(device=dev, run_id=run_id)

    def release_sync(self, lease: Lease) -> None:
        with self._lock:
            did = lease.device.id
            self._busy.discard(did)
            # lease 持有的是 acquire 当时的 Device 对象，refresh 后池里已换成新对象，两处都要复位
            for dev in (lease.device, self._devices.get(did)):
                if dev is not None and dev.state != "offline":
                    dev.state = "ready"

    async def acquire(self, device_id: str, run_id: str | None = None) -> Lease:
        return await asyncio.to_thread(self.acquire_sync, device_id, run_id)

    async def release(self, lease: Lease) -> None:
        await asyncio.to_thread(self.release_sync, lease)
