"""任务仓储, 封装 Job 的增删改查."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from .models import Job, Schedule, utcnow


class JobRepository:
    """基于 SQLAlchemy AsyncSession 的任务仓储."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def create(
        self,
        kind: str,
        payload: dict[str, Any],
        *,
        max_attempts: int = 3,
    ) -> Job:
        """创建 pending 任务."""
        job = Job(
            id=str(uuid.uuid4()),
            kind=kind,
            status="pending",
            payload=payload,
            max_attempts=max(1, max_attempts),
        )
        async with self._session_factory() as session:
            session.add(job)
            await session.commit()
            await session.refresh(job)
            return job

    async def get(self, job_id: str) -> Job | None:
        """按 ID 查询任务."""
        async with self._session_factory() as session:
            return await session.get(Job, job_id)

    async def list_jobs(
        self,
        *,
        status: str | None = None,
        kind: str | None = None,
        limit: int = 50,
    ) -> list[Job]:
        """列出任务, 默认按创建时间倒序."""
        stmt = select(Job)
        if status:
            stmt = stmt.where(Job.status == status)
        if kind:
            stmt = stmt.where(Job.kind == kind)
        stmt = stmt.order_by(Job.created_at.desc()).limit(max(1, limit))
        async with self._session_factory() as session:
            result = await session.scalars(stmt)
            return list(result)

    async def claim_next(self) -> Job | None:
        """原子领取最早的一个已到期的 pending 任务并置为 running."""
        now = utcnow()
        next_id = (
            select(Job.id)
            .where(
                Job.status == "pending",
                or_(Job.next_run_at.is_(None), Job.next_run_at <= now),
            )
            .order_by(Job.created_at)
            .limit(1)
            .scalar_subquery()
        )
        stmt = (
            update(Job)
            .where(Job.id == next_id)
            .values(
                status="running",
                started_at=now,
                updated_at=now,
                next_run_at=None,
                message="执行中",
                error=None,
            )
            .returning(Job)
        )
        async with self._session_factory() as session:
            result = await session.execute(stmt)
            job = result.scalar_one_or_none()
            await session.commit()
            return job

    async def update_progress(
        self,
        job_id: str,
        progress: float,
        *,
        message: str | None = None,
    ) -> None:
        """更新运行中任务的进度."""
        async with self._session_factory() as session:
            await session.execute(
                update(Job)
                .where(Job.id == job_id, Job.status == "running")
                .values(
                    progress=max(0.0, min(1.0, progress)),
                    message=message,
                    updated_at=utcnow(),
                )
            )
            await session.commit()

    async def mark_succeeded(
        self,
        job_id: str,
        result: dict[str, Any] | None,
    ) -> None:
        """标记任务成功."""
        async with self._session_factory() as session:
            await session.execute(
                update(Job)
                .where(Job.id == job_id, Job.status == "running")
                .values(
                    status="succeeded",
                    result=result,
                    progress=1.0,
                    message="已完成",
                    error=None,
                    finished_at=utcnow(),
                    updated_at=utcnow(),
                )
            )
            await session.commit()

    async def mark_failed(
        self,
        job_id: str,
        error: str,
        *,
        retryable: bool = True,
        retry_delay: float = 0.0,
    ) -> bool:
        """标记失败; 返回是否已重新排队等待重试."""
        async with self._session_factory() as session:
            job = await session.get(Job, job_id)
            if job is None or job.status == "cancelled":
                return False
            now = utcnow()
            job.attempts += 1
            job.error = error
            job.updated_at = now
            if retryable and job.attempts < job.max_attempts:
                delay = max(0.0, retry_delay)
                job.status = "pending"
                job.progress = 0.0
                job.next_run_at = now + timedelta(seconds=delay) if delay > 0 else None
                job.message = f"等待重试 ({delay:.0f}s 后)" if delay > 0 else "等待重试"
                job.started_at = None
                await session.commit()
                return True
            job.status = "failed"
            job.next_run_at = None
            job.message = "失败"
            job.finished_at = now
            await session.commit()
            return False

    async def cancel(self, job_id: str) -> bool:
        """取消 pending 或 running 任务; 已结束任务返回 False."""
        async with self._session_factory() as session:
            job = await session.get(Job, job_id)
            if job is None or job.status in {"succeeded", "failed", "cancelled"}:
                return False
            job.status = "cancelled"
            job.message = "已取消"
            job.finished_at = utcnow()
            job.updated_at = utcnow()
            await session.commit()
            return True

    async def is_cancelled(self, job_id: str) -> bool:
        """检查任务是否已被取消."""
        async with self._session_factory() as session:
            status = await session.scalar(select(Job.status).where(Job.id == job_id))
            return status == "cancelled"

    async def recover_running(self) -> int:
        """把进程重启后遗留的 running 任务重新排队."""
        async with self._session_factory() as session:
            result = await session.execute(
                update(Job)
                .where(Job.status == "running")
                .values(
                    status="pending",
                    started_at=None,
                    next_run_at=None,
                    message="进程重启, 已重新排队",
                    updated_at=utcnow(),
                )
            )
            await session.commit()
            return int(getattr(result, "rowcount", 0) or 0)

    async def create_schedule(
        self,
        schedule_id: str,
        kind: str,
        cron: str,
        payload: dict[str, Any],
        *,
        enabled: bool = True,
    ) -> Schedule:
        """创建 Cron 调度配置."""
        async with self._session_factory() as session:
            existing = await session.get(Schedule, schedule_id)
            if existing is not None:
                raise ValueError(f"Cron 任务已存在: {schedule_id}")
            schedule = Schedule(
                id=schedule_id,
                kind=kind,
                cron=cron,
                payload=payload,
                enabled=enabled,
            )
            session.add(schedule)
            await session.commit()
            await session.refresh(schedule)
            return schedule

    async def get_schedule(self, schedule_id: str) -> Schedule | None:
        """按名称查询 Cron 调度."""
        async with self._session_factory() as session:
            return await session.get(Schedule, schedule_id)

    async def list_schedules(self, *, enabled: bool | None = None) -> list[Schedule]:
        """列出 Cron 调度."""
        stmt = select(Schedule)
        if enabled is not None:
            stmt = stmt.where(Schedule.enabled == enabled)
        stmt = stmt.order_by(Schedule.created_at)
        async with self._session_factory() as session:
            result = await session.scalars(stmt)
            return list(result)

    async def set_schedule_enabled(self, schedule_id: str, enabled: bool) -> Schedule | None:
        """启用或禁用指定 Cron 调度."""
        async with self._session_factory() as session:
            schedule = await session.get(Schedule, schedule_id)
            if schedule is None:
                return None
            schedule.enabled = enabled
            schedule.updated_at = utcnow()
            await session.commit()
            await session.refresh(schedule)
            return schedule

    async def delete_schedule(self, schedule_id: str) -> bool:
        """删除 Cron 调度."""
        async with self._session_factory() as session:
            schedule = await session.get(Schedule, schedule_id)
            if schedule is None:
                return False
            await session.delete(schedule)
            await session.commit()
            return True
