"""CoreDevice 画面采集源（iOS 26/27 实测；pymobiledevice3 screen-capture，无 WDA/无外接采集）。

通过子进程调用 pymobiledevice3 CLI（`phonectl.pmd3.cmd`：源码 `-m pymobiledevice3`，冻结态 `phonectl pmd3 --`）
抓取屏幕 PNG，再按质量参数转 JPEG 返回（与 CaptureSource 的 frame_jpeg 契约一致）。
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable

from phonectl.devices.capture import CaptureError, validate_image
from phonectl.devices.coredevice_ddi import clean_detail, run_pmd3_with_ddi_retry


class CoreDeviceCapture:
    def __init__(self, udid: str, *, runner: Callable[[list[str], float], str] | None = None,
                 timeout: float = 30.0):
        self.udid = str(udid)
        self._runner = runner
        self.timeout = float(timeout)
        self.closed = False
        self.calls = 0

    def _exec(self, args: list[str], timeout: float) -> tuple[int, str, str]:
        env = dict(os.environ)
        env.pop("PYTHONPATH", None)
        env["PYMOBILEDEVICE3_UDID"] = self.udid
        from phonectl import pmd3

        try:
            p = subprocess.run(pmd3.cmd(list(args)),
                               capture_output=True, text=True, timeout=timeout, env=env)
        except subprocess.TimeoutExpired as exc:
            raise CaptureError(f"coredevice_capture_timeout: {timeout}s") from exc
        return p.returncode, p.stdout or "", p.stderr or ""

    def _run(self, args: list[str], timeout: float) -> str:
        if self._runner is not None:
            return str(self._runner(args, timeout))
        rc, out, err = run_pmd3_with_ddi_retry(args, udid=self.udid, timeout=timeout,
                                               exec_fn=self._exec)
        if rc != 0:
            raise CaptureError(f"coredevice_capture_error({rc}): {clean_detail(err or out, 300)}")
        return out

    def frame_jpeg(self, quality: int = 60) -> bytes:
        if self.closed:
            raise CaptureError("采集源已关闭")
        self.calls += 1
        fd, tmp = tempfile.mkstemp(prefix="cd-shot-", suffix=".png")
        os.close(fd)
        path = Path(tmp)
        try:
            try:
                self._run(["developer", "core-device", "screen-capture", "screenshot", str(path)],
                          self.timeout)
            except CaptureError:
                raise
            except Exception as exc:  # noqa: BLE001
                raise CaptureError(f"coredevice_capture_error: {type(exc).__name__}: {exc}") from exc
            if not path.is_file() or path.stat().st_size == 0:
                raise CaptureError("coredevice_capture_error: 未生成截图文件")
            raw = validate_image(path.read_bytes())
            if raw[:2] == b"\xff\xd8":
                return raw
            # PNG → JPEG（PIL 已有；失败则原样返回 PNG，调用方按魔数识别）
            try:
                import io

                from PIL import Image

                buf = io.BytesIO()
                q = max(1, min(100, int(quality)))
                Image.open(io.BytesIO(raw)).convert("RGB").save(buf, format="JPEG", quality=q)
                return validate_image(buf.getvalue())
            except Exception:  # noqa: BLE001
                return raw
        finally:
            try:
                path.unlink(missing_ok=True)
            except Exception:  # noqa: BLE001
                pass

    def close(self) -> None:
        self.closed = True
