"""APScheduler 封装：cron / interval 定时跑流程。"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from phonectl.scheduler.store import ScheduleStore


class ScheduleError(ValueError):
    pass


class SchedulerService:
    def __init__(self, store_path: Path | str, fire: Callable[[dict[str, Any]], Any]):
        self.store = ScheduleStore(store_path)
        self.fire = fire
        self.sched = BackgroundScheduler(timezone="Asia/Shanghai")
        self._started = False

    # ---- 管理 ----
    def add(
        self,
        name: str,
        flow: str,
        *,
        device_id: str | None = None,
        cron: str | None = None,
        interval: float | None = None,
        flows: str | None = None,
        variables: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        if bool(cron) == bool(interval):
            raise ScheduleError("cron 和 interval 必须且只能给一个")
        if cron:
            try:
                CronTrigger.from_crontab(cron)
            except Exception as exc:  # noqa: BLE001
                raise ScheduleError(f"cron 不合法: {cron} ({exc})") from exc
        if interval is not None and interval <= 0:
            raise ScheduleError("interval 必须 > 0 秒")
        rec = {"name": name, "kind": "flow", "flow": flow, "flows": flows, "device_id": device_id,
               "cron": cron, "interval": interval, "vars": variables or {}, "payload": {}}
        self.store.upsert(rec)
        if self._started:
            self._schedule(rec)
        return self.store.get(name) or rec

    def add_ai(
        self,
        name: str,
        goal: str = "",
        *,
        template: str | None = None,
        devices: Any = None,
        dry_run: bool = False,
        max_steps: int = 8,
        max_tokens: int = 0,
        max_devices: int = 8,
        cron: str | None = None,
        interval: float | None = None,
    ) -> dict[str, Any]:
        """添加定时 AI 任务（kind=ai）：goal 或 template 二选一/组合；devices 为设备选择器。"""
        if bool(cron) == bool(interval):
            raise ScheduleError("cron 和 interval 必须且只能给一个")
        if cron:
            try:
                CronTrigger.from_crontab(cron)
            except Exception as exc:  # noqa: BLE001
                raise ScheduleError(f"cron 不合法: {cron} ({exc})") from exc
        if interval is not None and interval <= 0:
            raise ScheduleError("interval 必须 > 0 秒")
        goal = (goal or "").strip()
        if not goal and not template:
            raise ScheduleError("AI 定时任务需要 goal 或 template")
        if template:
            from phonectl.ai.agent import PROMPT_TEMPLATES

            if template not in PROMPT_TEMPLATES:
                raise ScheduleError(f"未知模板: {template}（可用: {', '.join(PROMPT_TEMPLATES)}）")
        payload = {"goal": goal, "template": template, "devices": devices,
                   "dry_run": bool(dry_run), "max_steps": int(max_steps),
                   "max_tokens": int(max_tokens), "max_devices": int(max_devices)}
        rec = {"name": name, "kind": "ai", "flow": "", "flows": None, "device_id": None,
               "cron": cron, "interval": interval, "vars": {}, "payload": payload}
        self.store.upsert(rec)
        if self._started:
            self._schedule(rec)
        return self.store.get(name) or rec

    def list(self) -> list[dict[str, Any]]:
        return self.store.list()

    def remove(self, name: str) -> bool:
        if self._started:
            try:
                self.sched.remove_job(name)
            except Exception:  # noqa: BLE001
                pass
        return self.store.delete(name)

    # ---- 生命周期 ----
    def _schedule(self, rec: dict[str, Any]) -> None:
        if not rec.get("enabled", True):
            return
        trigger = (
            CronTrigger.from_crontab(rec["cron"]) if rec.get("cron")
            else IntervalTrigger(seconds=float(rec["interval"]))
        )
        self.sched.add_job(
            self._fire, trigger=trigger, args=[rec["name"]], id=rec["name"],
            replace_existing=True, max_instances=1, coalesce=True,
        )

    def start(self) -> None:
        if self._started:
            return
        for rec in self.store.list():
            self._schedule(rec)
        self.sched.start()
        self._started = True

    def shutdown(self) -> None:
        if self._started:
            # 等待正在执行的任务结束，避免任务还在写库时 store 已关闭
            self.sched.shutdown(wait=True)
            self._started = False
        self.store.close()

    # ---- 触发 ----
    def _fire(self, name: str) -> None:
        rec = self.store.get(name)
        if rec is None:
            return
        try:
            result = self.fire(rec)
            run_id = getattr(result, "run_id", None)
            ok = bool(getattr(result, "ok", True))
            err = getattr(result, "error", None)
        except Exception as exc:  # noqa: BLE001
            run_id, ok, err = None, False, f"{type(exc).__name__}: {exc}"
        self.store.record_run(name, run_id=run_id, ok=ok, error=err)
