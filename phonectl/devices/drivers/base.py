"""驱动协议：iOS(WDA)/Android(ADB) 都实现同一套接口，坐标一律归一化 0..1。"""
from __future__ import annotations

from typing import Protocol

from phonectl.models import Device, Observation


class DriverError(RuntimeError):
    pass


class Driver(Protocol):
    platform: str

    def list_devices(self) -> list[Device]: ...

    def observe(self, device_id: str) -> Observation: ...

    def screenshot(self, device_id: str) -> bytes: ...

    def tap(self, device_id: str, x: float, y: float, *, norm: bool = True) -> None: ...

    def swipe(
        self,
        device_id: str,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        duration_ms: int = 300,
        *,
        norm: bool = True,
    ) -> None: ...

    def type_text(self, device_id: str, text: str) -> None: ...

    def press(self, device_id: str, key: str) -> None: ...

    def launch(self, device_id: str, bundle: str) -> None: ...

    def screen_size(self, device_id: str) -> tuple[int, int]: ...
