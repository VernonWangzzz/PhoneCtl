"""HID 传输层：通过 ESP32-S3 板卡 USB 串口发送 JSON-line 命令。

协议：host → board 一行 JSON（如 {"cmd":"tap","x":100,"y":200}），
board → host 一行 JSON（{"ok":true} 或 {"ok":false,"error":"..."}）。
pyserial 是可选依赖（pyproject extra `hid`）；测试可注入 serial 对象。
"""
from __future__ import annotations

import json
import threading
import time
from typing import Any, Callable


class HidTransportError(RuntimeError):
    pass


class SerialHidTransport:
    def __init__(self, port: str, *, baudrate: int = 115200, default_timeout: float = 2.0,
                 serial_factory: Callable[[str, int, float], Any] | None = None):
        self.port = port
        self.baudrate = int(baudrate)
        self.default_timeout = float(default_timeout)
        self._serial_factory = serial_factory
        self._serial: Any = None
        self._lock = threading.RLock()

    # ---- 生命周期 ----
    def _open(self) -> Any:
        if self._serial_factory is not None:
            return self._serial_factory(self.port, self.baudrate, self.default_timeout)
        try:
            import serial  # type: ignore[import-not-found]
        except Exception as exc:  # noqa: BLE001
            raise HidTransportError("缺少 pyserial：pip install '.[hid]'") from exc
        try:
            return serial.Serial(self.port, self.baudrate, timeout=self.default_timeout)
        except Exception as exc:  # noqa: BLE001
            raise HidTransportError(f"串口打开失败 {self.port}: {exc}") from exc

    def connect(self) -> None:
        with self._lock:
            if self._serial is not None:
                try:
                    if getattr(self._serial, "is_open", True):
                        return
                except Exception:  # noqa: BLE001
                    pass
                self.close()
            self._serial = self._open()

    def close(self) -> None:
        with self._lock:
            s, self._serial = self._serial, None
            if s is None:
                return
            try:
                s.close()
            except Exception:  # noqa: BLE001
                pass

    @property
    def connected(self) -> bool:
        return self._serial is not None

    # ---- 调用 ----
    def call(self, cmd: dict[str, Any], timeout: float | None = None) -> dict[str, Any]:
        """发送一条命令并等待一行 JSON 响应；失败不抛异常，返回 {"ok": false, "error": ...}。"""
        to = float(self.default_timeout if timeout is None else timeout)
        with self._lock:
            try:
                self.connect()
                s = self._serial
                assert s is not None
                try:
                    s.timeout = to
                except Exception:  # noqa: BLE001
                    pass
                line = json.dumps(cmd, ensure_ascii=False, separators=(",", ":")) + "\n"
                s.write(line.encode("utf-8"))
                try:
                    s.flush()
                except Exception:  # noqa: BLE001
                    pass
                deadline = time.monotonic() + to
                while True:
                    raw = s.readline()
                    if isinstance(raw, str):
                        raw = raw.encode("utf-8", "replace")
                    if raw:
                        text = raw.decode("utf-8", "replace").strip()
                        if not text:
                            continue
                        if not text.startswith(("{", "[")):
                            # 固件调试日志行忽略，继续读下一行
                            continue
                        try:
                            data = json.loads(text)
                        except Exception as exc:  # noqa: BLE001
                            return {"ok": False, "error": f"bad_response: {exc}"}
                        if not isinstance(data, dict):
                            return {"ok": False, "error": "bad_response: not_object"}
                        return data
                    if time.monotonic() >= deadline:
                        return {"ok": False, "error": "timeout"}
            except Exception as exc:  # noqa: BLE001
                self.close()
                return {"ok": False, "error": f"transport_error: {type(exc).__name__}: {exc}"}

    def status(self, timeout: float | None = None) -> dict[str, Any]:
        return self.call({"cmd": "status"}, timeout=timeout)
