"""基于 APScheduler 的 Cron 任务调度."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from apscheduler.job import Job as SchedulerJob
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from .manager import TaskManager

logger = logging.getLogger(__name__)


def validate_cron(expression: str) -> None:
    """校验标准 5 段 Cron 表达式, 无效时抛 ValueError."""
    CronTrigger.from_crontab(expression, timezone="UTC")


def next_cron_fire_time(
    expression: str,
    *,
    after: datetime | None = None,
) -> datetime | None:
    """计算标准 5 段 Cron 表达式的下次 UTC 触发时间."""
    trigger = CronTrigger.from_crontab(expression, timezone="UTC")
    base = after or datetime.now(UTC)
    fire_time: datetime | None = trigger.get_next_fire_time(None, base)
    return fire_time


class JobScheduler:
    """把 Cron 触发的任务提交给 TaskManager."""

    def __init__(self, manager: TaskManager, *, timezone: str = "UTC") -> None:
        self._manager = manager
        self._scheduler = AsyncIOScheduler(timezone=timezone)
        self._started = False

    def add_cron_job(
        self,
        *,
        job_id: str,
        kind: str,
        payload: dict[str, Any],
        cron: str,
    ) -> None:
        """注册标准 5 段 Cron 表达式."""
        trigger = CronTrigger.from_crontab(cron, timezone=self._scheduler.timezone)
        self._scheduler.add_job(
            self._submit,
            trigger=trigger,
            id=job_id,
            replace_existing=True,
            kwargs={"kind": kind, "payload": payload},
        )

    def get_job(self, job_id: str) -> SchedulerJob | None:
        """查询已注册的调度任务."""
        return self._scheduler.get_job(job_id)

    async def _submit(self, kind: str, payload: dict[str, Any]) -> None:
        job = await self._manager.submit(kind, payload)
        logger.info("Cron 任务已提交: %s (%s)", job.id, kind)

    def start(self) -> None:
        """启动调度器."""
        if not self._started:
            self._scheduler.start()
            self._started = True

    def shutdown(self, wait: bool = False) -> None:
        """停止调度器."""
        if self._started:
            self._scheduler.shutdown(wait=wait)
            self._started = False
