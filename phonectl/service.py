"""应用服务层：组装设备池 / 感知链 / 流程执行 / 并发 runs / 录制（CLI、HTTP、MCP 共用）。"""
from __future__ import annotations

import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from phonectl.config import Config
from phonectl.devices.pool import Busy, DevicePool
from phonectl.flows.engine import FlowEngine
from phonectl.flows.recorder import Recorder
from phonectl.flows.schema import Flow, FlowError, load_flows_file
from phonectl.models import LocateResult, Observation, RunResult
from phonectl.perceive.factory import build_chain


@dataclass
class RunHandle:
    run_id: str
    flow: str
    device_id: str
    state: str = "running"  # running | done | error
    result: RunResult | None = None
    error: str | None = None
    events: list[dict[str, Any]] = field(default_factory=list)
    created_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    done: threading.Event = field(default_factory=threading.Event, repr=False)

    def snapshot(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "flow": self.flow,
            "device_id": self.device_id,
            "state": self.state,
            "error": self.error,
            "result": self.result.model_dump() if self.result else None,
            "events": list(self.events),
        }


class AppState:
    def __init__(self, cfg: Config, *, pool: DevicePool | None = None, chain: Any = None):
        self.cfg = cfg
        self.cfg.ensure_dirs()
        self.pool = pool or DevicePool([_default_driver(cfg)])
        self.chain = chain or build_chain(cfg)
        self.recorder = Recorder()
        self.runs: dict[str, RunHandle] = {}
        # 集群共享（postgres 后端由 create_app 注入；单机为 None，保持原行为）
        self.presence: Any = None
        self.replica_id: str | None = None
        self.replica_url: str = ""
        self.route_store: Any = None
        self.config_store: Any = None
        self.run_bus: Any = None
        self._runs_lock = threading.Lock()
        self.pruned_runs: list[dict[str, Any]] = []
        if cfg.retention_days > 0:
            from phonectl.retention import prune_runs

            self.pruned_runs = prune_runs(cfg.runs_dir, cfg.retention_days)

    # ---- 设备 ----
    def refresh_devices(self) -> list[Any]:
        return self.pool.refresh()

    def device_id(self, want: str | None = None) -> str:
        if want:
            return want
        devs = self.pool.list_devices()
        if not devs:
            raise RuntimeError("没有已连接设备")
        return devs[0].id

    def driver(self, device_id: str) -> Any:
        return self.pool.driver_for(device_id)

    # ---- 客户端（桌面 app）状态 ----
    def update_status(self) -> dict[str, Any]:
        from phonectl import client_info

        return client_info.update_status()

    def client_status(self) -> dict[str, Any]:
        """环境自检 + 授权 + 更新 + LLM 设置（`GET /client/status` / `phonectl client status` 共用）。"""
        from phonectl import client_info

        return client_info.build_status(self.cfg)

    # ---- 感知 ----
    def observe(self, device_id: str) -> Observation:
        return self.driver(device_id).observe(device_id)

    def screenshot(self, device_id: str) -> bytes:
        return self.driver(device_id).screenshot(device_id)

    def locate(self, device_id: str, target: str, by: str = "auto") -> LocateResult:
        drv = self.driver(device_id)
        obs = drv.observe(device_id)
        try:
            shot = drv.screenshot(device_id)
        except Exception:  # noqa: BLE001
            shot = None
        return self.chain.locate(obs, shot, target, by=by)

    def repair(self, device_id: str | None = None, *, rebuild: bool = False) -> bool:
        """对驱动做一次显式修复（WDA 签名过期/掉线）；rebuild=True 强制重新签名。"""
        devs = self.pool.list_devices()
        did = device_id or (devs[0].id if devs else None)
        if not did:
            raise RuntimeError("没有设备可修复")
        drv = self.driver(did)
        repair = getattr(drv, "repair", None)
        if repair is None:
            raise RuntimeError(f"驱动 {type(drv).__name__} 不支持 repair")
        try:
            if rebuild:
                return bool(repair(rebuild=True, device_id=did))
            return bool(repair(device_id=did))
        except TypeError:
            # 其它驱动 repair(rebuild=False) 无 device_id 参数，保持旧签名
            if rebuild:
                return bool(repair(rebuild=True))
            return bool(repair())

    def tap_text(self, device_id: str, target: str, by: str = "auto") -> LocateResult:
        res = self.locate(device_id, target, by=by)
        self.driver(device_id).tap(device_id, res.bbox.cx, res.bbox.cy)
        return res

    def tap_xy(self, device_id: str, x: float, y: float, norm: bool = True) -> None:
        self.driver(device_id).tap(device_id, x, y, norm=norm)

    def swipe(self, device_id: str, x1: float, y1: float, x2: float, y2: float,
              duration_ms: int = 300, norm: bool = True) -> None:
        self.driver(device_id).swipe(device_id, x1, y1, x2, y2, duration_ms, norm=norm)

    def press(self, device_id: str, key: str) -> None:
        """按键（home / back 等，白名单由驱动决定）；不支持的键由驱动抛 DriverError。"""
        drv = self.driver(device_id)
        drv.press(device_id, key)

    def type_text(self, device_id: str, text: str, *, submit: bool = False) -> None:
        drv = self.driver(device_id)
        if submit:
            try:
                drv.type_text(device_id, text, submit=True)
                return
            except TypeError as exc:
                from phonectl.devices.drivers.base import DriverError

                raise DriverError(f"当前驱动 {type(drv).__name__} 不支持 submit/回车提交") from exc
        drv.type_text(device_id, text)

    def wait_text(self, device_id: str, text: str, timeout: float = 6.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() <= deadline:
            if text.casefold() in (self.observe(device_id).screen_text or "").casefold():
                return True
            time.sleep(0.4)
        return False

    # ---- 流程 ----
    def flows_path(self, flows: str | None = None) -> Path:
        if flows:
            p = Path(flows).expanduser()
            return p if p.is_absolute() else Path.cwd() / p
        return self.cfg.profiles_dir / "flows.json"

    def load_flows(self, flows: str | None = None, variables: dict[str, str] | None = None,
                   raw: dict[str, Any] | None = None) -> dict[str, Flow]:
        if raw is not None:
            from phonectl.flows.schema import parse_flows_data

            return parse_flows_data(raw, variables)
        path = self.flows_path(flows)
        if not path.exists():
            raise FlowError(f"找不到流程文件: {path}")
        return load_flows_file(path, variables)

    def run_sync(
        self,
        flow_name: str,
        device_id: str | None = None,
        variables: dict[str, str] | None = None,
        *,
        flows: str | None = None,
        run_id: str | None = None,
        flows_data: dict[str, Any] | None = None,
    ) -> RunResult:
        """同步跑一条流程（持有设备 lease）。"""
        did = self.device_id(device_id)
        flow = self.load_flows(flows, variables, raw=flows_data).get(flow_name)
        if flow is None:
            raise FlowError(f"没有流程 {flow_name!r}")
        lease = self.pool.acquire_sync(did, run_id)
        try:
            engine = FlowEngine(self.driver(did), self.chain, self.cfg)
            return engine.run(did, flow, variables, run_id=run_id or lease.run_id)
        finally:
            self.pool.release_sync(lease)

    def start_run(
        self,
        flow_name: str,
        device_id: str | None = None,
        variables: dict[str, str] | None = None,
        *,
        flows: str | None = None,
        flows_data: dict[str, Any] | None = None,
    ) -> RunHandle:
        """异步起一条 run（后台线程），返回 handle。"""
        did = self.device_id(device_id)
        flows_map = self.load_flows(flows, variables, raw=flows_data)
        if flow_name not in flows_map:
            raise FlowError(f"没有流程 {flow_name!r}")
        run_id = f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{flow_name}-{uuid.uuid4().hex[:6]}"
        handle = RunHandle(run_id=run_id, flow=flow_name, device_id=did)
        with self._runs_lock:
            self.runs[run_id] = handle

        def emit(ev: dict[str, Any]) -> None:
            handle.events.append(ev)
            bus = getattr(self, "run_bus", None)
            if bus is not None:
                try:
                    bus.publish(run_id, ev)
                except Exception:  # noqa: BLE001
                    pass

        if getattr(self, "presence", None) is not None and getattr(self, "replica_id", None):
            try:
                self.presence.register_run(run_id, self.replica_id, did)
            except Exception:  # noqa: BLE001
                pass
        _rs = getattr(self, "route_store", None)
        if _rs is not None and getattr(self, "replica_url", ""):
            try:
                _rs.learn(f"run:{run_id}", self.replica_url)
            except Exception:  # noqa: BLE001
                pass
        emit({"type": "start", "run_id": run_id, "flow": flow_name, "device_id": did})

        def worker() -> None:
            try:
                res = self.run_sync(flow_name, did, variables, flows=flows, run_id=run_id,
                                    flows_data=flows_data)
                handle.result = res
                handle.state = "done"
                for st in res.steps:
                    emit({"type": "step", "index": st.get("index"),
                          "op": st.get("op"), "verdict": st.get("verdict"),
                          "detail": st.get("detail")})
                emit({"type": "done", "ok": res.ok, "error": res.error})
            except Exception as exc:  # noqa: BLE001
                handle.error = f"{type(exc).__name__}: {exc}"
                handle.state = "error"
                emit({"type": "error", "error": handle.error})
            finally:
                handle.done.set()

        threading.Thread(target=worker, daemon=True, name=f"run-{run_id}").start()
        return handle

    def run_status(self, run_id: str) -> dict[str, Any]:
        handle = self.runs.get(run_id)
        if handle is None:
            raise KeyError(f"未知 run: {run_id}")
        return handle.snapshot()

    def fanout(
        self,
        flow_name: str,
        device_ids: list[str] | None = None,
        variables: dict[str, str] | None = None,
        *,
        flows: str | None = None,
        max_workers: int = 4,
        jitter_ms: int = 0,
        flow_map: dict[str, str] | None = None,
        flows_data: dict[str, Any] | None = None,
    ) -> list[RunResult]:
        """同一条流程广播到多台设备并发执行；单台失败/忙不拖累其它。

        flow_map: 按平台选不同流程（如 {"ios": "ios-settings", "android": "android-settings"}）。
        jitter_ms>0 时每台设备起跑前随机延迟 0..jitter_ms（群控时错开点击，降低同拍特征）。
        """
        import random

        devs = device_ids if device_ids is not None else [d.id for d in self.pool.list_devices()]
        if not devs:
            return []
        platforms = {d.id: d.platform for d in self.pool.list_devices()}
        if flow_map:
            available = self.load_flows(flows, variables)
            for did in devs:
                plat = platforms.get(did, "")
                fn = flow_map.get(plat, flow_name)
                if not fn or fn not in available:
                    raise FlowError(f"设备 {did}（平台 {plat or '?'}）没有可用流程: {fn!r}")

        def one(did: str) -> RunResult:
            if jitter_ms > 0:
                time.sleep(random.uniform(0, jitter_ms) / 1000.0)
            fn = flow_name
            if flow_map:
                fn = flow_map.get(platforms.get(did, ""), flow_name) or flow_name
            try:
                return self.run_sync(fn, did, variables, flows=flows, flows_data=flows_data)
            except Busy as exc:
                now = datetime.now().isoformat(timespec="seconds")
                return RunResult(run_id=f"busy-{did}", device_id=did, flow=fn, ok=False,
                                 error=str(exc), started_at=now, finished_at=now)
            except Exception as exc:  # noqa: BLE001
                now = datetime.now().isoformat(timespec="seconds")
                return RunResult(run_id=f"error-{did}", device_id=did, flow=fn, ok=False,
                                 error=f"{type(exc).__name__}: {exc}", started_at=now, finished_at=now)

        with ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(devs)))) as pool:
            return list(pool.map(one, devs))

    def broadcast(
        self,
        group: str,
        device_ids: list[str],
        flow_name: str,
        variables: dict[str, str] | None = None,
        *,
        flows: str | None = None,
        jitter_ms: int = 800,
        max_workers: int = 4,
        flows_data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        flows_map = self.load_flows(flows, variables, raw=flows_data)
        if flow_name not in flows_map:
            raise FlowError(f"没有流程 {flow_name!r}")
        results = self.fanout(flow_name, device_ids, variables, flows=flows,
                              max_workers=max_workers, jitter_ms=jitter_ms, flows_data=flows_data)
        ok = sum(1 for r in results if r.ok)
        return {
            "group": group,
            "flow": flow_name,
            "total": len(results),
            "ok": ok,
            "failed": len(results) - ok,
            "runs": [r.model_dump() for r in results],
        }


    def broadcast_action(
        self,
        device_ids: list[str],
        action: str,
        params: dict[str, Any] | None = None,
        *,
        jitter_ms: int = 300,
        max_workers: int = 4,
    ) -> dict[str, Any]:
        """同步动作广播：同一 tap/swipe/type 并发下发到多台设备（随机错峰、单台失败隔离）。"""
        import random

        if action not in ("tap", "swipe", "type"):
            raise ValueError(f"action 必须是 tap/swipe/type，收到 {action!r}")
        p = params or {}
        devs = list(device_ids or [])
        if not devs:
            raise ValueError("device_ids 不能为空")

        def one(did: str) -> dict[str, Any]:
            if jitter_ms > 0:
                time.sleep(random.uniform(0, jitter_ms) / 1000.0)
            try:
                if action == "tap":
                    self.tap_xy(did, float(p["x"]), float(p["y"]), norm=bool(p.get("norm", True)))
                elif action == "swipe":
                    self.swipe(did, float(p["x1"]), float(p["y1"]), float(p["x2"]), float(p["y2"]),
                               int(p.get("duration_ms", 300)), norm=bool(p.get("norm", True)))
                else:
                    self.type_text(did, str(p["text"]))
                return {"device_id": did, "ok": True}
            except Exception as exc:  # noqa: BLE001
                return {"device_id": did, "ok": False, "error": f"{type(exc).__name__}: {exc}"}

        with ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(devs)))) as pool:
            results = list(pool.map(one, devs))
        ok = sum(1 for r in results if r["ok"])
        return {"action": action, "total": len(results), "ok": ok,
                "failed": len(results) - ok, "results": results}


def _default_driver(cfg: Config) -> Any:
    from phonectl.devices.factory import default_driver

    return default_driver(cfg)
