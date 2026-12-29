"""把多个平台驱动合成一个 Driver 接口，按 device_id 路由。"""
from __future__ import annotations

from typing import Any, Iterable

from phonectl.devices.drivers.base import DriverError
from phonectl.models import Device, Observation


class CompositeDriver:
    platform = "multi"

    def __init__(self, drivers: Iterable[Any]):
        self.drivers = list(drivers)
        self._route: dict[str, Any] = {}

    def _for(self, device_id: str) -> Any:
        drv = self._route.get(device_id)
        if drv is not None:
            return drv
        try:
            self.list_devices()
        except Exception:  # noqa: BLE001
            pass
        drv = self._route.get(device_id)
        if drv is not None:
            return drv
        for d in self.drivers:
            try:
                if any(dev.id == device_id for dev in d.list_devices()):
                    self._route[device_id] = d
                    return d
            except Exception:  # noqa: BLE001
                continue
        raise DriverError(f"未知设备: {device_id}")

    @property
    def locked(self) -> bool:
        """任一子驱动报锁屏即视为 locked（供 DevicePool.refresh 置设备状态）。"""
        return any(bool(getattr(d, "locked", False)) for d in self.drivers)

    @property
    def needs_repair(self) -> bool:
        return any(bool(getattr(d, "needs_repair", False)) for d in self.drivers)

    def device_flags(self, device_id: str) -> tuple[bool, bool]:
        """按设备所属子驱动返回 (needs_repair, locked)，避免一个平台的状态串到另一个平台的设备上。"""
        try:
            d = self._for(device_id)
        except DriverError:
            return False, False
        per = getattr(d, "device_flags", None)
        if callable(per):
            try:
                return per(device_id)
            except Exception:  # noqa: BLE001
                pass
        return (bool(getattr(d, "needs_repair", False)),
                bool(getattr(d, "locked", False)))

    def list_devices(self) -> list[Device]:
        """合并多驱动设备列表（同 id 去重）：可用设备优先于 needs_repair/offline；
        显式驱动优先于 fallback 驱动（CoreDeviceDriver）；同级保持先出现的驱动。
        """
        order: list[str] = []
        chosen: dict[str, tuple[Device, Any, bool, bool]] = {}
        for d in self.drivers:
            try:
                devs = d.list_devices()
            except Exception:  # noqa: BLE001
                continue
            per = getattr(d, "device_flags", None)
            dn = bool(getattr(d, "needs_repair", False))
            dl = bool(getattr(d, "locked", False))
            fallback = bool(getattr(d, "fallback", False))
            for dev in devs:
                try:
                    if callable(per):
                        nr, locked = per(dev.id)
                    else:
                        nr, locked = dn, dl
                except Exception:  # noqa: BLE001
                    nr, locked = dn, dl
                eff = "needs_repair" if nr else ("locked" if locked else dev.state)
                bad = eff in ("needs_repair", "offline")
                if dev.id not in chosen:
                    chosen[dev.id] = (dev, d, bad, fallback)
                    order.append(dev.id)
                    continue
                pdev, pd, pbad, pfallback = chosen[dev.id]
                replace = False
                if pbad and not bad:
                    replace = True
                elif pfallback and not fallback:
                    replace = True
                if replace:
                    chosen[dev.id] = (dev, d, bad, fallback)
        out: list[Device] = []
        self._route = {}
        for did in order:
            dev, d, _, _ = chosen[did]
            per = getattr(d, "device_flags", None)
            if callable(per):
                try:
                    nr, locked = per(did)
                    if nr:
                        dev.state = "needs_repair"
                    elif locked:
                        dev.state = "locked"
                except Exception:  # noqa: BLE001
                    pass
            self._route[did] = d
            out.append(dev)
        return out

    def observe(self, device_id: str) -> Observation:
        return self._for(device_id).observe(device_id)

    def screenshot(self, device_id: str) -> bytes:
        return self._for(device_id).screenshot(device_id)

    def screenshot_jpeg(self, device_id: str, quality: int = 60) -> bytes:
        """流式抓帧：优先用驱动的快速 JPEG 路径（Android raw screencap），否则转码。"""
        drv = self._for(device_id)
        fn = getattr(drv, "screenshot_jpeg", None)
        if fn is not None:
            return fn(device_id, quality)
        from phonectl.stream import to_jpeg

        return to_jpeg(drv.screenshot(device_id), quality)

    def tap(self, device_id: str, x: float, y: float, *, norm: bool = True) -> None:
        return self._for(device_id).tap(device_id, x, y, norm=norm)

    def swipe(self, device_id: str, x1: float, y1: float, x2: float, y2: float,
              duration_ms: int = 300, *, norm: bool = True) -> None:
        return self._for(device_id).swipe(device_id, x1, y1, x2, y2, duration_ms, norm=norm)

    def type_text(self, device_id: str, text: str, *, submit: bool = False) -> None:
        drv = self._for(device_id)
        if submit:
            try:
                return drv.type_text(device_id, text, submit=True)
            except TypeError as exc:
                raise DriverError(f"当前驱动 {type(drv).__name__} 不支持 submit/回车提交") from exc
        return drv.type_text(device_id, text)

    def press(self, device_id: str, key: str) -> None:
        return self._for(device_id).press(device_id, key)

    def launch(self, device_id: str, bundle: str) -> None:
        return self._for(device_id).launch(device_id, bundle)

    def screen_size(self, device_id: str) -> tuple[int, int]:
        return self._for(device_id).screen_size(device_id)

    def repair(self, device_id: str | None = None, *, rebuild: bool = False) -> bool:
        """把 repair 委托给拥有该设备（或第一个支持 repair）的驱动。"""
        candidates = []
        for d in self.drivers:
            fn = getattr(d, "repair", None)
            if fn is None:
                continue
            try:
                ids = {x.id for x in d.list_devices()}
            except Exception:  # noqa: BLE001
                ids = set()
            if device_id is None or device_id in ids or not ids:
                candidates.append((d, fn))
        if not candidates:
            raise DriverError("没有支持 repair 的驱动")
        for d, fn in candidates:
            ok = False
            if device_id is not None:
                # 优先把 device_id 传给支持按设备修复的驱动（MultiWdaDriver/HidDriver），
                # 避免一台设备的 repair 触发其它设备重签/重连。
                try:
                    ok = fn(rebuild=rebuild, device_id=device_id) if rebuild else fn(device_id=device_id)
                except TypeError:
                    ok = fn(rebuild=rebuild) if rebuild else fn()
            else:
                ok = fn(rebuild=rebuild) if rebuild else fn()
            if ok:
                return True
        return False
