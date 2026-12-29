"""iOS 驱动：复用 ~/iPhone-use 的 MCP stdio server（MIT）。

只做协议适配，不复制业务：iPhone Use 提供 WDA 驱动，本文件把它翻译成
phonectl 的统一 Driver 接口（归一化坐标 / Observation / Device）。
"""
from __future__ import annotations

import base64
import json
import os
import select
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from phonectl.config import Config, default_config
from phonectl.devices.drivers.base import DriverError
from phonectl.models import Device, Observation

TOOL_ALIAS = {
    "observe": "pua_observe",
    "find": "pua_find",
    "tap": "pua_tap",
    "type_text": "pua_type_text",
    "swipe": "pua_swipe",
    "wait": "pua_wait",
    "launch": "pua_launch_app",
    "launch_app": "pua_launch_app",
    "press_button": "pua_press_button",
    "apps": "pua_apps",
    "ready": "pua_ready",
    "setup": "pua_setup",
    "home": "pua_press_button",
    "screen_action": "pua_screen_action",
    "doctor": "pua_doctor",
    "screen": "pua_screen",
    "batch": "pua_batch",
    "scroll_find": "pua_scroll_find",
    "collect_list": "pua_collect_list",
}


class PuaClient:
    """iPhone Use MCP 的 stdio client（单会话常驻）。"""

    def __init__(self, root: Path, data_root: Path, *, state_dir: Path | None = None,
                 log_name: str = "pua-server.log"):
        import threading

        self.root = Path(root)
        self.data_root = Path(data_root)
        self.state_dir = Path(state_dir) if state_dir else None
        self.proc: subprocess.Popen | None = None
        self.counter = 0
        self.log_path = self.data_root / log_name
        self._lock = threading.RLock()

    def start(self) -> None:
        if self.proc and self.proc.poll() is None:
            return
        if not (self.root / "server" / "iphone_use.py").is_file():
            raise DriverError(f"找不到 iPhone Use：{self.root}（设 IPHONE_USE_DIR 指向它）")
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        env.pop("PYTHONPATH", None)
        env["IPHONE_USE_ANALYTICS"] = "0"
        env["DO_NOT_TRACK"] = "1"
        if self.state_dir is not None:
            env["IPHONE_USE_STATE_DIR"] = str(self.state_dir)
        stream = open(self.log_path, "ab", buffering=0)
        self._stream = stream
        from phonectl import platforms as _platforms

        server_py = self.root / "server" / "iphone_use.py"
        # 冻结态：sys.executable 是 phonectl 本体，用内置 `run-py` 子命令跑这个纯 Python 脚本
        cmd = ([sys.executable, "run-py", str(server_py)] if _platforms.is_frozen()
               else [sys.executable, str(server_py)])
        self.proc = subprocess.Popen(
            cmd,
            cwd=str(self.root),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=stream,
            text=True,
            env=env,
        )
        self._rpc(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "phone-ctl", "version": "0.1"},
            },
        )
        self._notify("notifications/initialized", {})

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            try:
                assert self.proc.stdin is not None
                self.proc.stdin.close()
            except Exception:  # noqa: BLE001
                pass
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.terminate()

    def _notify(self, method: str, params: dict[str, Any]) -> None:
        assert self.proc and self.proc.stdin
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": method, "params": params}) + "\n")
        self.proc.stdin.flush()

    def _readline(self, timeout: float) -> str:
        assert self.proc and self.proc.stdout
        ready, _, _ = select.select([self.proc.stdout], [], [], timeout)
        if not ready:
            raise DriverError(f"iPhone Use MCP 超时（{timeout}s 无响应，看 {self.log_path}）")
        line = self.proc.stdout.readline()
        if not line:
            raise DriverError(f"iPhone Use MCP server 退出（看 {self.log_path}）")
        return line

    def _rpc(self, method: str, params: dict[str, Any], timeout: float = 90.0) -> dict[str, Any]:
        assert self.proc and self.proc.stdin
        self.counter += 1
        rid = self.counter
        self.proc.stdin.write(
            json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}) + "\n"
        )
        self.proc.stdin.flush()
        # 跳过 server 主动发的通知（无 id）
        while True:
            msg = json.loads(self._readline(timeout))
            if msg.get("id") == rid:
                break
        if "error" in msg:
            raise DriverError(f"MCP error: {msg['error']}")
        return msg["result"]

    def call(self, tool: str, args: dict[str, Any] | None = None, timeout: float = 60.0) -> dict[str, Any]:
        # iPhone Use 是单会话、逐条 JSON-RPC；多线程并发调用（HTTP 轮询 + 操作）必须串行
        with self._lock:
            self.start()
            name = TOOL_ALIAS.get(tool, tool)
            res = self._rpc("tools/call", {"name": name, "arguments": dict(args or {})}, timeout=timeout)
            text: list[str] = []
            images: list[str] = []
            for part in res.get("content", []):
                if part.get("type") == "text":
                    text.append(part.get("text", ""))
                elif part.get("type") == "image":
                    images.append(part.get("data", ""))
            raw = "\n".join(text)
            data: dict[str, Any]
            try:
                parsed = json.loads(raw)
                data = parsed if isinstance(parsed, dict) else {"_raw": raw}
            except Exception:  # noqa: BLE001
                data = {"_raw": raw}
            data["_tool"] = name
            data["_is_error"] = bool(res.get("isError"))
            if images:
                data["_image_b64"] = images[0]
            return data


def _parse_devicectl(data: dict[str, Any]) -> list[Device]:
    """把 devicectl list devices 的 JSON 变成 Device 列表。

    USB 接上但 tunnel 空闲时 tunnelState 是 'disconnected'（transportType=wired 且 pairingState=paired），
    这仍是可用真机；未连接的会是 'unavailable' 或 transportType 为空。
    """
    out: list[Device] = []
    for dev in (data.get("result") or {}).get("devices", []):
        hp = dev.get("hardwareProperties") or {}
        cp = dev.get("connectionProperties") or {}
        dp = dev.get("deviceProperties") or {}
        if hp.get("reality") not in (None, "physical"):
            continue
        udid = hp.get("udid")
        if not udid:
            continue
        tunnel = cp.get("tunnelState")
        wired = cp.get("transportType") == "wired" and cp.get("pairingState") == "paired"
        if tunnel != "connected" and not wired:
            continue
        name = dp.get("name") or hp.get("name") or ""
        out.append(Device(id=udid, platform="ios", name=name, state="ready",
                          meta={"tunnel": tunnel, "transport": cp.get("transportType")}))
    return out


def _devices_from_devicectl(timeout: float = 40) -> list[Device]:
    """列出 USB 上可用的 iPhone。"""
    import shutil

    if not shutil.which("xcrun"):
        return []
    fd, path = tempfile.mkstemp(suffix=".json")
    os.close(fd)
    try:
        subprocess.run(
            ["xcrun", "devicectl", "list", "devices", "--json-output", path],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return []
    finally:
        Path(path).unlink(missing_ok=True)
    return _parse_devicectl(data)


def snap_bottom_edge_swipe(x1: float, y1: float, x2: float, y2: float, w: int, h: int) -> tuple[float, float, float, float, bool]:
    """把「屏幕底部 4% 带内起手的向上拖拽」起点吸附到底边（h-3），让 iOS 系统手势（回主屏/多任务）能识别。

    真机实测（iPhone 16 Pro / iOS 27.3，文件 App 里上划回主屏）：起手 y=865/874 完全不反应，y=870/874 必触发；
    所以只要 y1 >= 0.96h、向上位移 >= 0.10h、水平漂移 <= 竖直位移的 60%，就把 y1 改成 h-3。
    返回 (x1, y1, x2, y2, snapped)。
    """
    if y1 >= h * 0.96 and (y1 - y2) >= h * 0.10 and abs(x2 - x1) <= abs(y1 - y2) * 0.6:
        return x1, float(h - 3), x2, y2, True
    return x1, y1, x2, y2, False


class WdaDriver:
    platform = "ios"

    def __init__(self, cfg: Config | None = None, *, udid: str | None = None):
        self.cfg = cfg or default_config()
        self.udid = udid
        log_name = "pua-server.log" if not udid else f"pua-server-{udid[-6:]}.log"
        self.client = PuaClient(self.cfg.iphone_use_dir, self.cfg.data_root,
                                state_dir=self.cfg.iphone_use_state, log_name=log_name)
        self._viewport: dict[str, int] | None = None
        self._ready = False
        self.needs_repair = False
        self.locked = False
        self.repair_attempts = 0
        self.last_build_at = self._load_last_build_at()
        self._mjpeg: Any = None
        self._mjpeg_configured = False

    # ---- 基础设施 ----
    def list_devices(self) -> list[Device]:
        devs = _devices_from_devicectl()
        target = self.udid or self._configured_udid()
        if target:
            return [d for d in devs if d.id == target]
        return devs

    def device_flags(self, device_id: str) -> tuple[bool, bool]:
        return (bool(self.needs_repair), bool(self.locked))

    def _configured_udid(self) -> str:
        """iPhone Use state/config.json 里配置的 udid（单会话单设备）。"""
        try:
            cfg_path = self.cfg.iphone_use_state / "config.json"
            return str(json.loads(cfg_path.read_text(encoding="utf-8")).get("udid") or "")
        except Exception:  # noqa: BLE001
            return ""

    def _assert_supported(self, device_id: str) -> str:
        """返回本次操作目标 udid；每个 WdaDriver 会话由 MultiWdaDriver 绑定单个 udid。"""
        return self._device(device_id)

    def _device(self, device_id: str) -> str:
        return device_id or self.udid or ""
    def _check(self, data: dict[str, Any], what: str) -> dict[str, Any]:
        if data.get("_is_error") or data.get("error") or data.get("_transport_error"):
            err = data.get("error") or data
            raise DriverError(f"{what} 失败: {json.dumps(err, ensure_ascii=False)[:400]}")
        return data

    def _try_ready(self) -> dict[str, Any]:
        try:
            data = self.client.call("ready", {"recover": True, "screenshot": False})
        except Exception:  # noqa: BLE001 - 新设备 WDA 未启动时先视为未就绪，让 ensure_ready 走 setup start
            return {}
        err = data.get("error") or {}
        if err.get("code") == "phone_locked":
            self.locked = True
            self._ready = False
            return {}
        if data.get("_is_error") or data.get("_transport_error") or err:
            # pua_unreachable / WDA 尚未启动：返回未就绪，后续 ensure_ready 会尝试 setup start
            return {}
        if data.get("ready"):
            self.locked = False
            return data
        return {}

    def ensure_ready(self, device_id: str = "") -> None:
        self._assert_supported(device_id)
        if self._ready:
            if self.needs_repair:
                # needs_repair 可能是上次 repair()/瞬时失败留下的陈旧标记；`_ready=True` 时复核一次，
                # 能 ready 就清掉，避免「画面正常却一直显示 WDA 需修复」。
                if self._try_ready():
                    self.needs_repair = False
                else:
                    self._ready = False
            if self._ready:
                return
        status = self.client.call("setup", {"action": "status"}, timeout=30)
        if status.get("_is_error") or status.get("error"):
            err = status.get("error") or status
            code = err.get("code") if isinstance(err, dict) else ""
            if code == "device_busy":
                raise DriverError("iPhone Use 正被另一个会话占用（先停掉其它 phonectl/ios-ctl 进程）")
            raise DriverError(f"iPhone Use 状态读取失败: {json.dumps(err, ensure_ascii=False)[:200]}")
        if not status.get("configured"):
            raise DriverError("iPhone Use 尚未配置设备（先按 iPhone Use 的 setup 配置 udid/team_id/bundle_id）")
        service = status.get("service") or {}
        if not service.get("ready"):
            self.client.call("setup", {"action": "start", "wait_seconds": 20}, timeout=40)
        ready = self._try_ready()
        if not ready and self.locked:
            # 锁屏不是服务问题，重启 WDA 没用；等用户解锁
            raise DriverError("iPhone 已锁屏：请解锁并保持亮屏（建议 设置→显示与亮度→自动锁定→永不），解锁后重试")
        if not ready:
            # 典型场景：WDA 签名 7 天过期 / Runner 掉线 → 有界重试一次 start（复用已有构建）
            self.repair_attempts += 1
            try:
                self.client.call("setup", {"action": "start", "wait_seconds": 20}, timeout=40)
                ready = self._try_ready()
            except Exception:  # noqa: BLE001
                ready = {}
            if not ready and self.locked:
                raise DriverError("iPhone 已锁屏：请解锁并保持亮屏后再试")
        if not ready and self._rebuild_allowed():
            # 重签兜底：setup build（重新签名安装）→ start → ready；带冷却避免每次请求都卡构建
            ready = self._rebuild()
            if not ready and self.locked:
                raise DriverError("iPhone 已锁屏：请解锁并保持亮屏后再试")
        if not ready:
            self.needs_repair = True
            raise DriverError(
                "WDA 未就绪（可能签名过期/桥未连）：已尝试重启/重签仍失败；"
                "请执行 phonectl repair --rebuild 或查看 repair.log"
            )
        self.needs_repair = False
        vp = ready.get("viewport") or {}
        if vp.get("width") and vp.get("height"):
            self._viewport = {"width": int(vp["width"]), "height": int(vp["height"])}
        self._ready = True

    def _repair_log(self, msg: str) -> None:
        try:
            path = self.cfg.data_root / "repair.log"
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as f:
                f.write(f"{datetime.now().isoformat(timespec='seconds')} {msg}\n")
        except Exception:  # noqa: BLE001
            pass

    def _cooldown_path(self) -> Path:
        key = self.udid or "primary"
        return Path(self.cfg.data_root) / "wda_rebuild" / f"{key}.json"

    def _load_last_build_at(self) -> float:
        try:
            data = json.loads(self._cooldown_path().read_text(encoding="utf-8"))
            return float(data.get("last_build_at") or 0.0)
        except Exception:  # noqa: BLE001
            return 0.0

    def _save_last_build_at(self) -> None:
        try:
            p = self._cooldown_path()
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps({"last_build_at": float(self.last_build_at)}), encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass

    def _rebuild_allowed(self) -> bool:
        return (time.time() - self.last_build_at) >= self.cfg.wda_rebuild_cooldown_s

    def _rebuild(self) -> dict[str, Any]:
        """重新签名并启动：setup build（job）→ 轮询 status → start → ready。失败返回 {}。"""
        self.last_build_at = time.time()
        self._save_last_build_at()
        self._repair_log("rebuild: setup build -> start")
        try:
            # build 要求没有运行中的 owned start job：先 stop（会短暂中断 WDA）
            stop_res = self.client.call("setup", {"action": "stop"}, timeout=30)
            self._repair_log("rebuild: setup stop -> " + json.dumps(
                {k: stop_res.get(k) for k in ("ok", "stopped_jobs", "error")}, ensure_ascii=False)[:200])
            # iPhone Use 的 build 是异步 job，且不接受 wait_seconds（只有 start/status 支持）
            res = self.client.call("setup", {"action": "build"}, timeout=30)
            job_id = res.get("job_id") or (res.get("job") or {}).get("id")
            build_ok = bool(res.get("ok"))
            if job_id:
                deadline = time.time() + self.cfg.wda_rebuild_timeout_s
                state = "queued"
                while time.time() < deadline:
                    st = self.client.call("setup", {"action": "status", "job_id": job_id}, timeout=30)
                    job = (st.get("jobs") or [{}])[0] or {}
                    state = str(job.get("state") or "").lower()
                    if state == "succeeded":
                        build_ok = True
                        break
                    if state in ("failed", "interrupted", "stopped", "cancelled"):
                        build_ok = False
                        self._repair_log(f"setup build job {job_id} {state}: {str(job.get('error') or '')[:200]}")
                        break
                    time.sleep(1.0)
                else:
                    build_ok = False
                    self._repair_log(f"setup build job {job_id} timeout after {self.cfg.wda_rebuild_timeout_s}s (state={state})")
            self._repair_log(
                f"setup build ok={build_ok} job={job_id} " + json.dumps(
                    {k: res.get(k) for k in ("error",)}, ensure_ascii=False)[:200]
            )
            if not build_ok:
                return {}
            self.client.call("setup", {"action": "start", "wait_seconds": 25}, timeout=45)
            ready = self._try_ready()
        except Exception as exc:  # noqa: BLE001
            self._repair_log(f"rebuild error: {type(exc).__name__}: {exc}")
            return {}
        self._repair_log("rebuild ready" if ready else "rebuild not ready")
        return ready

    def repair(self, rebuild: bool = False) -> bool:
        """显式修复：rebuild=True 走 setup build 重新签名；否则仅 start + ready。"""
        self._repair_log(f"repair(rebuild={rebuild}) requested")
        self._reset_mjpeg()
        if rebuild:
            ready = self._rebuild()
        else:
            try:
                self.client.call("setup", {"action": "start", "wait_seconds": 25}, timeout=45)
                ready = self._try_ready()
            except Exception:  # noqa: BLE001
                ready = {}
        self.repair_attempts += 1
        if not ready and self._ready:
            # setup start 偶发超时/拒绝但 WDA 实际还活着：复核 ready，避免把正常状态误标 needs_repair
            ready = self._try_ready()
        if ready:
            self.needs_repair = False
            self.locked = False
            self._ready = True
            vp = ready.get("viewport") or {}
            if vp.get("width") and vp.get("height"):
                self._viewport = {"width": int(vp["width"]), "height": int(vp["height"])}
            return True
        if self.locked:
            # 锁屏不是 WDA 坏了，解锁即可；不要标 needs_repair（否则解锁后徽标残留）
            self.needs_repair = False
            return False
        self.needs_repair = True
        return False

    def _vp(self, device_id: str) -> dict[str, int]:
        if self._viewport:
            return self._viewport
        obs = self.observe(device_id)
        if obs.width and obs.height:
            self._viewport = {"width": obs.width, "height": obs.height}
        else:
            self._viewport = {"width": 402, "height": 874}
        return self._viewport

    # ---- 观测 ----
    @staticmethod
    def _obs_data(data: dict[str, Any]) -> dict[str, Any]:
        if isinstance(data.get("observation"), dict):
            return data["observation"]
        if "nodes" in data or "app" in data:
            return data
        return {}

    def observe(self, device_id: str) -> Observation:
        self.ensure_ready(device_id)
        data = self.client.call("observe", {"mode": "both", "max_nodes": 200})
        data = self._check(data, "observe")
        obs = self._obs_data(data)
        nodes = obs.get("nodes") or []
        parts: list[str] = []
        for n in nodes:
            label = str(n.get("label") or "").strip()
            name = str(n.get("name") or "").strip()
            val_raw = n.get("value")
            val = str(val_raw).strip() if val_raw not in (None, "") else ""
            base = label or name or val
            if val and val != base and val not in ("0%",):
                base = f"{base}[{val}]" if base else val
            if base:
                parts.append(base)
        text = " ".join(parts).strip()
        vp = obs.get("viewport") or self._viewport or {}
        w = int(vp.get("width") or 0) or None
        h = int(vp.get("height") or 0) or None
        if w and h:
            self._viewport = {"width": w, "height": h}
        shot_path = None
        image = obs.get("image") or {}
        if isinstance(image, dict) and image.get("path"):
            shot_path = image["path"]
        elif data.get("_image_b64"):
            out = self.cfg.runs_dir / f"obs-{int(time.time() * 1000)}.png"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(base64.b64decode(data["_image_b64"]))
            shot_path = str(out)
        return Observation(
            device_id=device_id, screen_text=text, nodes=nodes, shot_path=shot_path, width=w, height=h
        )

    def screenshot(self, device_id: str) -> bytes:
        self.ensure_ready(device_id)
        data = self.client.call("observe", {"mode": "screenshot"})
        data = self._check(data, "screenshot")
        if data.get("_image_b64"):
            return base64.b64decode(data["_image_b64"])
        obs = self._obs_data(data)
        p = (obs.get("image") or {}).get("path")
        if p and Path(p).exists():
            return Path(p).read_bytes()
        raise DriverError("截图失败：iPhone Use 没有返回图片")

    # ---- 快速画面流（参考 ios-ctl：WDA 自带 MJPEG 9100 端口） ----
    def _wda_local_port(self) -> int:
        env_port = os.environ.get("PHONECTL_WDA_PORT")
        if env_port and env_port.isdigit():
            return int(env_port)
        try:
            cfg_path = self.cfg.iphone_use_state / "config.json"
            return int(json.loads(cfg_path.read_text(encoding="utf-8")).get("local_port") or 18110)
        except Exception:  # noqa: BLE001
            return 18110

    def _reset_mjpeg(self) -> None:
        if self._mjpeg is not None:
            try:
                self._mjpeg.close()
            except Exception:  # noqa: BLE001
                pass
        self._mjpeg = None
        self._mjpeg_configured = False

    def _ensure_mjpeg(self, device_id: str) -> Any:
        udid = self._assert_supported(device_id) or self._configured_udid()
        if not udid or not self.cfg.iphone_use_state.exists():
            return None
        if self._mjpeg is None:
            from phonectl.devices.wda_stream import WdaMjpegStream

            self._mjpeg = WdaMjpegStream(udid, self.cfg.iphone_use_state / "runtime" / "forward")
        if not self._mjpeg_configured:
            from phonectl.devices.wda_stream import configure_wda_mjpeg

            if configure_wda_mjpeg(self._wda_local_port(), self.cfg.ios_stream_quality):
                self._mjpeg_configured = True
        thread = self._mjpeg._thread
        if thread is None or not thread.is_alive():
            self._mjpeg.start()
        return self._mjpeg

    def screenshot_jpeg(self, device_id: str, quality: int = 60) -> bytes:
        """流式取帧快速路径：优先 WDA MJPEG 最新帧（≈20fps 源，本地零等待）；
        过期/流不可用时回退常规截图（锁屏会在那里抛 DriverError）。"""
        try:
            mj = self._ensure_mjpeg(device_id)
        except Exception:  # noqa: BLE001
            mj = None
        if mj is not None:
            frame = mj.fresh()
            if frame:
                return frame
        from phonectl.stream import to_jpeg

        return to_jpeg(self.screenshot(device_id), quality)

    def screen_size(self, device_id: str) -> tuple[int, int]:
        vp = self._vp(device_id)
        return vp["width"], vp["height"]

    # ---- 动作 ----
    def tap(self, device_id: str, x: float, y: float, *, norm: bool = True) -> None:
        self.ensure_ready(device_id)
        w, h = self.screen_size(device_id)
        px, py = (x * w, y * h) if norm else (x, y)
        px, py = int(round(px)), int(round(py))
        if not (0 <= px <= w and 0 <= py <= h):
            raise DriverError(f"点按越界 ({px},{py}) 不在 0..{w}×0..{h}")
        data = self.client.call(
            "screen_action", {"action": "tap", "x": px, "y": py, "width": w, "height": h}
        )
        if data.get("_is_error") or data.get("error") or data.get("_transport_error"):
            data = self.client.call("tap", {"x": px, "y": py})
        self._check(data, "tap")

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
    ) -> None:
        self.ensure_ready(device_id)
        w, h = self.screen_size(device_id)
        if norm:
            x1, y1, x2, y2 = x1 * w, y1 * h, x2 * w, y2 * h
        # iOS 系统级底部手势（上滑回主屏/多任务）需要起手点落在最底部 ~8pt 边缘带里，见 snap_bottom_edge_swipe
        x1, y1, x2, y2, edge_snap = snap_bottom_edge_swipe(x1, y1, x2, y2, w, h)
        # iPhone Use 的 drag duration 是「起点按住时长」，必须 < iOS 长按阈值
        duration = max(0.05, min(0.3, duration_ms / 1000.0))
        data = self.client.call(
            "screen_action",
            {
                "action": "drag",
                "x": int(round(x1)),
                "y": int(round(y1)),
                "to_x": int(round(x2)),
                "to_y": int(round(y2)),
                "duration": duration,
                "width": w,
                "height": h,
            },
        )
        first = data
        fell_back = False
        if data.get("_is_error") or data.get("error") or data.get("_transport_error"):
            fell_back = True
            dx, dy = x2 - x1, y2 - y1
            direction = ("down" if dy > 0 else "up") if abs(dy) >= abs(dx) else ("right" if dx > 0 else "left")
            data = self.client.call("swipe", {"direction": direction})
        if os.environ.get("PHONECTL_SWIPE_DEBUG"):
            try:
                info = {
                    "ts": time.time(), "device_id": device_id,
                    "from": [round(x1, 1), round(y1, 1)], "to": [round(x2, 1), round(y2, 1)],
                    "duration": duration, "viewport": [w, h], "fell_back": fell_back, "edge_snap": edge_snap,
                    "screen_action": first, "final": data,
                }
                (self.cfg.data_root / "swipe-debug.json").write_text(json.dumps(info, ensure_ascii=False, default=str)[:4000], encoding="utf-8")
            except Exception:
                pass
        self._check(data, "swipe")

    def type_text(self, device_id: str, text: str, *, submit: bool = False) -> None:
        self.ensure_ready(device_id)
        args: dict[str, Any] = {"text": text, "verify": True}
        if submit:
            args["submit"] = True
        data = self.client.call("type_text", args)
        self._check(data, "type_text")

    def press(self, device_id: str, key: str) -> None:
        self.ensure_ready(device_id)
        if key == "home":
            # iPhone Use 默认不轮询前台，Home 返回时可能还没切到 SpringBoard；verify 让它在 2s 内确认前台
            data = self.client.call("press_button", {"name": "home", "verify": True})
            self._check(data, "home")
        elif key == "back":
            data = self.client.call(
                "swipe", {"direction": "right", "region": {"x": 0, "y": 300, "width": 360, "height": 200}}
            )
            self._check(data, "back")
        else:
            raise DriverError(f"未知按键: {key}")

    def launch(self, device_id: str, bundle: str) -> None:
        self.ensure_ready(device_id)
        if bundle in self.cfg.metro_bundles:
            self._launch_with_metro(device_id, bundle)
            return
        data = self.client.call("launch_app", {"bundle_id": bundle, "verify": True})
        self._check(data, "launch")

    # ---- React Native debug 包：Metro + -RCT_jsLocation ----
    def _metro_url(self) -> str:
        return f"http://127.0.0.1:{self.cfg.metro_port}/status"

    def _metro_running(self) -> bool:
        import urllib.request

        try:
            with urllib.request.urlopen(self._metro_url(), timeout=3) as resp:
                return b"packager-status:running" in resp.read(200)
        except Exception:  # noqa: BLE001
            return False

    def _ensure_metro(self, wait_seconds: float = 120) -> None:
        if self._metro_running():
            return
        if not self.cfg.app_repo:
            raise DriverError(
                "RN debug 包需要 Metro：先设 PHONECTL_APP_REPO 指向 RN 工程目录（PHONECTL_METRO_BUNDLES 声明走 Metro 的 bundle）"
            )
        repo = Path(self.cfg.app_repo).expanduser()
        if not (repo / "package.json").is_file():
            raise DriverError(
                f"RN debug 包需要 Metro，但找不到工程 {repo}（设 PHONECTL_APP_REPO 或换 --bundle）"
            )
        env = dict(os.environ)
        env.pop("PYTHONPATH", None)
        env["NODE_OPTIONS"] = "--max-old-space-size=8192"
        log_path = self.cfg.data_root / "metro.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        stream = open(log_path, "ab", buffering=0)
        try:
            subprocess.Popen(
                ["yarn", "start"], cwd=str(repo), stdout=stream, stderr=stream,
                stdin=subprocess.DEVNULL, env=env, start_new_session=True,
            )
        finally:
            stream.close()
        deadline = time.time() + wait_seconds
        while time.time() < deadline:
            time.sleep(2)
            if self._metro_running():
                return
        raise DriverError(f"Metro {wait_seconds:.0f}s 内未就绪，看 {log_path}")

    @staticmethod
    def _lan_ip() -> str:
        for iface in ("en0", "en1"):
            try:
                out = subprocess.run(["ipconfig", "getifaddr", iface], capture_output=True,
                                     text=True, timeout=5).stdout.strip()
                if out:
                    return out
            except Exception:  # noqa: BLE001
                continue
        return ""

    def _launch_with_metro(self, device_id: str, bundle: str) -> None:
        self._ensure_metro()
        ip = self._lan_ip()
        if not ip:
            raise DriverError("取不到本机局域网 IP（en0/en1），无法带 Metro 地址启动 RN debug 包")
        out = subprocess.run(
            ["xcrun", "devicectl", "device", "process", "launch", "--device", device_id,
             "--terminate-existing", "--", bundle, "-RCT_jsLocation", f"{ip}:{self.cfg.metro_port}"],
            capture_output=True, text=True, timeout=60,
        )
        if out.returncode != 0:
            tail = (out.stderr or out.stdout or "")[-200:]
            raise DriverError(f"devicectl 启动 {bundle} 失败: {tail}")
        time.sleep(8)


# ---------------------------------------------------------------------------
# 多 iPhone：每台设备一个独立 iPhone Use 会话（独立 state_dir + usbmux local_port）
# ---------------------------------------------------------------------------

def _load_iphone_use_config(state_dir: Path) -> dict[str, Any]:
    try:
        return json.loads((Path(state_dir) / "config.json").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def _port_available(port: int) -> bool:
    import socket

    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
        return True


def prepare_device_state_dir(cfg: Config, udid: str) -> Path:
    """为额外 iPhone 准备独立 iPhone Use state 目录（复制签名配置 + 唯一 local_port）。"""
    import stat

    base_state = Path(cfg.iphone_use_state)
    base_conf = _load_iphone_use_config(base_state)
    if not base_conf:
        raise DriverError(f"缺少 iPhone Use 基础配置 {base_state / 'config.json'}（先完成一次 setup configure）")
    root = Path(cfg.data_root) / "iphone-use-devices"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    state_dir = root / udid
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    cfg_path = state_dir / "config.json"
    existing = _load_iphone_use_config(state_dir)
    used_ports = {int(base_conf.get("local_port") or 18110)}
    for other in root.iterdir():
        if other.is_dir() and other != state_dir:
            oc = _load_iphone_use_config(other)
            if oc.get("local_port"):
                used_ports.add(int(oc["local_port"]))
    if existing and existing.get("udid") == udid and existing.get("local_port"):
        if int(existing["local_port"]) not in used_ports - {int(existing["local_port"])}:
            pass
        merged = {**base_conf, **existing, "udid": udid}
        merged["local_port"] = int(existing["local_port"])
        merged.setdefault("device_port", int(base_conf.get("device_port") or 8100))
        cfg_path.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            os.chmod(cfg_path, stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            pass
        return state_dir
    port = 18111
    while port in used_ports or not _port_available(port):
        port += 1
    data = dict(base_conf)
    data["udid"] = udid
    data["local_port"] = port
    data.setdefault("device_port", 8100)
    cfg_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.chmod(cfg_path, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass
    return state_dir


class MultiWdaDriver:
    """多 iPhone 驱动：USB 上每台 iPhone 绑定一个独立 WdaDriver/iPhone Use 会话。

    同一台 Mac 可同时控制多台 iPhone：每台独立 state 目录（签名配置、derived_data、
    usbmux 转发 local_port）与独立 PuaClient，互不串台；画面流按各自 udid 走 MJPEG。
    """

    platform = "ios"

    def __init__(self, cfg: Config, *, device_lister: Any = None, child_factory: Any = None):
        self.cfg = cfg
        self._device_lister = device_lister or (lambda: _devices_from_devicectl())
        self._make_child_fn = child_factory
        self._children: dict[str, WdaDriver] = {}
        self._configured = str(_load_iphone_use_config(cfg.iphone_use_state).get("udid") or "")

    def _make_child(self, dev: Device) -> WdaDriver:
        if self._make_child_fn is not None:
            return self._make_child_fn(dev)
        if not self._configured or dev.id == self._configured:
            return WdaDriver(self.cfg, udid=dev.id)
        import dataclasses

        state_dir = prepare_device_state_dir(self.cfg, dev.id)
        child_cfg = dataclasses.replace(self.cfg, iphone_use_state=state_dir)
        return WdaDriver(child_cfg, udid=dev.id)

    def list_devices(self) -> list[Device]:
        devs = self._device_lister()
        for dev in devs:
            if dev.id not in self._children:
                self._children[dev.id] = self._make_child(dev)
        return devs

    def _for(self, device_id: str) -> WdaDriver:
        if device_id not in self._children:
            try:
                self.list_devices()
            except Exception:  # noqa: BLE001
                pass
        child = self._children.get(device_id)
        if child is None:
            raise DriverError(f"未知 iOS 设备: {device_id}")
        return child

    def device_flags(self, device_id: str) -> tuple[bool, bool]:
        child = self._children.get(device_id)
        if child is None:
            return (False, False)
        return (bool(child.needs_repair), bool(child.locked))

    @property
    def needs_repair(self) -> bool:
        return any(bool(c.needs_repair) for c in self._children.values())

    @property
    def locked(self) -> bool:
        return any(bool(c.locked) for c in self._children.values())

    # ---- Driver 接口委托 ----
    def observe(self, device_id: str) -> Observation:
        return self._for(device_id).observe(device_id)

    def screenshot(self, device_id: str) -> bytes:
        return self._for(device_id).screenshot(device_id)

    def screenshot_jpeg(self, device_id: str, quality: int = 60) -> bytes:
        return self._for(device_id).screenshot_jpeg(device_id, quality)

    def screen_size(self, device_id: str) -> tuple[int, int]:
        return self._for(device_id).screen_size(device_id)

    def tap(self, device_id: str, x: float, y: float, *, norm: bool = True) -> None:
        return self._for(device_id).tap(device_id, x, y, norm=norm)

    def swipe(self, device_id: str, x1: float, y1: float, x2: float, y2: float,
              duration_ms: int = 300, *, norm: bool = True) -> None:
        return self._for(device_id).swipe(device_id, x1, y1, x2, y2, duration_ms, norm=norm)

    def type_text(self, device_id: str, text: str, *, submit: bool = False) -> None:
        if submit:
            return self._for(device_id).type_text(device_id, text, submit=True)
        return self._for(device_id).type_text(device_id, text)

    def press(self, device_id: str, key: str) -> None:
        return self._for(device_id).press(device_id, key)

    def launch(self, device_id: str, bundle: str) -> None:
        return self._for(device_id).launch(device_id, bundle)

    def repair(self, rebuild: bool = False, device_id: str = "") -> bool:
        if device_id:
            try:
                child = self._for(device_id)
            except DriverError:
                child = None
            if child is not None:
                return child.repair(rebuild=rebuild)
        children = list(self._children.values())
        if not children:
            # 尝试发现设备后再修
            try:
                self.list_devices()
                children = list(self._children.values())
            except Exception:  # noqa: BLE001
                children = []
        if not children:
            return False
        results = [c.repair(rebuild=rebuild) for c in children]
        return all(results)
