"""调度器 leader 监管：有 Redis 锁时只让 leader 启动 APScheduler，其余 follower 待命。

状态机（tick 一次 1s）：
- 无锁模式（未配置 PHONECTL_REDIS_URL）：首次 tick 直接 start，返回 promoted；
- 有锁模式：follower 尝试 acquire 失败 → follower；成功 → start（promoted）；
  leader 每 tick renew 失败（租约过期/被抢）→ shutdown 当前调度器（demoted）并回到 follower 等待重新竞选。
"""
from __future__ import annotations

from typing import Any, Callable

from phonectl.config import Config


class SchedulerSupervisor:
    def __init__(self, cfg: Config, *, lock: Any = None,
                 svc_factory: Callable[[], Any] | None = None):
        self.cfg = cfg
        self.lock = lock

        def _default_factory() -> Any:
            from phonectl.scheduler.ai_task import fire_schedule
            from phonectl.scheduler.jobs import SchedulerService

            def fire(rec: dict[str, Any]) -> Any:
                from phonectl.cli import _scheduler_tenant_store

                return fire_schedule(cfg, rec, tenant_store=_scheduler_tenant_store())

            return SchedulerService(cfg.data_root / "schedules.db", fire)

        self.svc_factory = svc_factory or _default_factory
        self.svc: Any = None
        self.is_leader = False

    def tick(self) -> str:
        """推进一次状态机，返回 event：promoted / follower / renewed / demoted。"""
        if self.lock is None:
            if not self.is_leader:
                self.svc = self.svc_factory()
                self.svc.start()
                self.is_leader = True
                return "promoted"
            return "renewed"
        if not self.is_leader:
            try:
                got = bool(self.lock.acquire())
            except Exception:  # noqa: BLE001 - Redis 抖动按 follower 处理，下个 tick 重试
                got = False
            if not got:
                return "follower"
            self.svc = self.svc_factory()
            self.svc.start()
            self.is_leader = True
            return "promoted"
        try:
            still = bool(self.lock.renew())
        except Exception:  # noqa: BLE001
            still = False
        if still:
            return "renewed"
        old = self.svc
        self.svc = None
        self.is_leader = False
        if old is not None:
            try:
                old.shutdown()
            except Exception:  # noqa: BLE001
                pass
        return "demoted"

    def shutdown(self) -> None:
        old = self.svc
        self.svc = None
        was_leader = self.is_leader
        self.is_leader = False
        if old is not None:
            try:
                old.shutdown()
            except Exception:  # noqa: BLE001
                pass
        if self.lock is not None and was_leader:
            try:
                self.lock.release()
            except Exception:  # noqa: BLE001
                pass
