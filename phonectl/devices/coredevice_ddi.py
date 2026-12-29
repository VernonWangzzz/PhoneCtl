"""CoreDevice DDI（DeveloperDiskImage）惰性挂载 + 状态探测。

iPhone 的 CoreDevice 路线（`pymobiledevice3 developer core-device ...`）要求设备上已挂载 DDI：
换一台新电脑、换一台新 iPhone、或手机重启后都处于「未挂载」，pymobiledevice3 会报：

    The device does not offer the com.apple.coredevice.<svc> service, which its
    DeveloperDiskImage provides, and none is mounted. Mount one with
    `pymobiledevice3 mounter auto-mount`.

`mounter auto-mount` 按 iOS 版本下载（iOS 17+ 是个性化 cryptex，要联网向 Apple 取 TSS 票据）
并挂载，已挂载时直接成功（幂等）。实测 iPhone 16 Pro / iOS 27.3：首次下载约 12 秒；挂载成功后
新服务要过几秒才对外可用（立即重试仍可能报 does not offer ...），所以重试带退避。

本模块提供：
- `ddi_missing(detail)`：判断 pymobiledevice3 的报错是不是「DDI 没挂」；
- `ensure_ddi_mounted(udid)`：幂等挂载（同一 udid 失败后 30s 内不重复尝试，避免每个请求
  都卡一次下载/签名超时）；
- `run_pmd3_with_ddi_retry(args, udid=..., timeout=..., exec_fn=...)`：跑一条 pmd3 命令，
  报「DDI 没挂」时自动挂载 + 退避重试（driver / capture 共用）；
- `attached_iphones()` / `probe(udid)`：USB 上的 iPhone 与它的 DDI / 开发者模式状态，
  给 doctor 自检与提示用（结果有短 TTL 缓存，别让每次状态查询都起子进程）。
"""
from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
import subprocess
import threading
import time
from typing import Any, Callable

# pymobiledevice3（11.83+）在 DDI 未挂载时的报错特征：
# exceptions.DeveloperDiskImageServiceError / remote_service._explain_missing_service
_MARKERS = (
    "none is mounted",
    "mounter auto-mount",
    "DeveloperDiskImageNotMounted",
)
# `mounter auto-mount` 遇到「cryptex 还在（卸载/安装过渡态）」时的报错：不算失败，挂载大概率在路上
_PENDING_MARKERS = (
    "cryptex already exists",
    "already mounted",
)
_RETRY_DELAYS = (0.8, 1.6, 3.2)   # 挂载成功后服务可用前的退避重试（实测约需 1–5 秒）

_DDI_MOUNT_PATH = "/System/Developer"
_FAIL_TTL = 30.0          # 挂载失败后多久内不再重试（秒）
_PROBE_TTL = 15.0         # probe 结果缓存（秒）

_lock = threading.Lock()
_mount_state: dict[str, tuple[float, bool, str]] = {}   # udid -> (ts, ok, detail)
_probe_state: dict[str, tuple[float, dict[str, Any]]] = {}


def clean_detail(text: Any, limit: int = 400) -> str:
    """压成一行、截断（错误文本带 pymobiledevice3 的日志前缀/换行，直接透给 UI 很难看）。"""
    return " ".join(str(text or "").split())[:limit]


def ddi_missing(detail: str) -> bool:
    """报错文本是否在说「DDI（DeveloperDiskImage）没挂载」。"""
    text = str(detail or "")
    return any(m in text for m in _MARKERS)


def reset_cache() -> None:
    """清空挂载/探测缓存（测试或手动重试时用）。"""
    with _lock:
        _mount_state.clear()
        _probe_state.clear()


def _env(udid: str = "") -> dict[str, str]:
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    if udid:
        env["PYMOBILEDEVICE3_UDID"] = str(udid)
    return env


def _pmd3_cmd(args: list[str]) -> list[str]:
    from phonectl import pmd3

    return pmd3.cmd(list(args))


def ensure_ddi_mounted(udid: str = "", *, timeout: float = 240.0) -> tuple[bool, str]:
    """`pymobiledevice3 mounter auto-mount`（幂等）。返回 `(ok, 详情)`。

    失败后同一 udid 30 秒内直接返回上次失败结果，不再重复起子进程（下载/签名最长会等几分钟）。
    调用方拿到 ok 后应重试原命令（见 `run_pmd3_with_ddi_retry`）。
    """
    key = str(udid or "")
    now = time.monotonic()
    with _lock:
        prev = _mount_state.get(key)
        if prev and not prev[1] and now - prev[0] < _FAIL_TTL:
            return False, prev[2]
        try:
            cmd = _pmd3_cmd(["mounter", "auto-mount"])
        except Exception as exc:  # noqa: BLE001
            detail = f"pmd3 不可用: {type(exc).__name__}: {exc}"
            _mount_state[key] = (now, False, detail)
            return False, detail
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                               env=_env(key))
        except subprocess.TimeoutExpired:
            detail = f"mounter auto-mount 超时（{timeout:.0f}s）"
            _mount_state[key] = (now, False, detail)
            return False, detail
        except Exception as exc:  # noqa: BLE001
            detail = f"mounter auto-mount 失败: {type(exc).__name__}: {exc}"
            _mount_state[key] = (now, False, detail)
            return False, detail
        detail = clean_detail((p.stderr or "") + " " + (p.stdout or ""), 300)
        ok = p.returncode == 0
        if not ok and any(m in detail for m in _PENDING_MARKERS):
            # cryptex 已在（卸载/安装过渡态）：不算失败，交给重试确认
            ok = True
        _mount_state[key] = (now, ok, detail)
        return ok, detail


def run_pmd3_with_ddi_retry(
    args: list[str],
    *,
    udid: str,
    timeout: float,
    exec_fn: Callable[[list[str], float], tuple[int, str, str]],
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[int, str, str]:
    """跑一条 pymobiledevice3 命令；报「DDI 没挂」时自动挂载并退避重试。返回 `(rc, out, err)`。

    `exec_fn(args, timeout)` 由调用方提供（各自带自己的超时异常类型）。挂载失败时把原因拼到 err 末尾。
    """
    rc, out, err = exec_fn(args, timeout)
    if rc == 0 or not ddi_missing(clean_detail(err or out)):
        return rc, out, err
    ok, mdetail = ensure_ddi_mounted(udid)
    if ok:
        for delay in _RETRY_DELAYS:
            sleep(delay)
            rc, out, err = exec_fn(args, timeout)
            if rc == 0 or not ddi_missing(clean_detail(err or out)):
                return rc, out, err
        return rc, out, err
    detail = clean_detail(err or out)
    return rc, out, f"{detail} | mounter auto-mount 失败: {mdetail}"


def attached_iphones(*, timeout: float = 4.0) -> list[dict[str, Any]]:
    """USB 上连着（usbmux 可见）的 iPhone 列表；没有/失败返回 []。"""
    try:
        p = subprocess.run(_pmd3_cmd(["usbmux", "list"]), capture_output=True, text=True,
                           timeout=timeout, env=_env())
    except Exception:  # noqa: BLE001
        return []
    if p.returncode != 0:
        return []
    try:
        rows = json.loads(p.stdout or "[]")
    except Exception:  # noqa: BLE001
        return []
    out: list[dict[str, Any]] = []
    if not isinstance(rows, list):
        return out
    for row in rows:
        if not isinstance(row, dict):
            continue
        udid = str(row.get("UniqueDeviceID") or row.get("Identifier") or "").strip()
        product = str(row.get("ProductType") or "")
        conn = str(row.get("ConnectionType") or "").upper()
        if not udid or (product and not product.startswith("iPhone")):
            continue
        if conn and conn != "USB":
            continue
        out.append({
            "udid": udid,
            "name": str(row.get("DeviceName") or udid),
            "ios_version": str(row.get("ProductVersion") or ""),
        })
    return out


def probe(udid: str, *, timeout: float = 8.0, cache: bool = True) -> dict[str, Any]:
    """探测一台设备的 CoreDevice 可用状态：`{ddi_mounted, ddi_version, developer_mode}`。

    任何一项查不到就是 `None`（不抛异常）。结果按 udid 缓存 `_PROBE_TTL` 秒。
    两条 pmd3 查询并行跑（doctor 在 /client/status 同步路径上，串行会让接口多等 1~2 秒）。
    """
    key = str(udid or "")
    now = time.monotonic()
    if cache:
        with _lock:
            hit = _probe_state.get(key)
            if hit and now - hit[0] < _PROBE_TTL:
                return dict(hit[1])

    def _mounter() -> tuple[bool | None, str | None]:
        try:
            p = subprocess.run(_pmd3_cmd(["mounter", "list"]), capture_output=True, text=True,
                               timeout=timeout, env=_env(key))
            if p.returncode != 0:
                return None, None
            imgs = json.loads(p.stdout or "[]")
            if not isinstance(imgs, list):
                return None, None
            for img in imgs:
                if not isinstance(img, dict):
                    continue
                if img.get("IsMounted") and str(img.get("MountPath") or "") == _DDI_MOUNT_PATH:
                    return True, str(img.get("PersonalizedImageVersion") or "") or None
            return False, None
        except Exception:  # noqa: BLE001
            return None, None

    def _dev_mode() -> bool | None:
        try:
            p = subprocess.run(_pmd3_cmd(["amfi", "developer-mode-status"]),
                               capture_output=True, text=True, timeout=timeout, env=_env(key))
            if p.returncode != 0:
                return None
            out = (p.stdout or "").strip().lower()
            if out.startswith("true"):
                return True
            if out.startswith("false"):
                return False
        except Exception:  # noqa: BLE001
            pass
        return None

    ddi_ok: bool | None = None
    ddi_ver: str | None = None
    dev_mode: bool | None = None
    try:
        with ThreadPoolExecutor(max_workers=2) as ex:
            f_ddi = ex.submit(_mounter)
            f_dev = ex.submit(_dev_mode)
            ddi_ok, ddi_ver = f_ddi.result(timeout=timeout + 2)
            dev_mode = f_dev.result(timeout=timeout + 2)
    except Exception:  # noqa: BLE001
        pass

    res: dict[str, Any] = {"udid": key, "ddi_mounted": ddi_ok, "ddi_version": ddi_ver,
                           "developer_mode": dev_mode}
    with _lock:
        _probe_state[key] = (now, dict(res))
    return res
