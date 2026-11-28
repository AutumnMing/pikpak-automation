"""本地异步任务调度与 Worker."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Mapping
from typing import Any

from ..storage.models import Job
from ..storage.repository import JobRepository
from .models import JobContext, JobHandler, JobInfo

logger = logging.getLogger(__name__)


class TaskManager:
    """基于持久化任务表和 asyncio Worker 的任务管理器."""

    def __init__(
        self,
        repository: JobRepository,
        handlers: Mapping[str, JobHandler],
        *,
        worker_count: int = 2,
        poll_interval: float = 1.0,
        retry_base_delay: float = 2.0,
        retry_max_delay: float = 60.0,
    ) -> None:
        self._repository = repository
        self._handlers = dict(handlers)
        self._worker_count = max(1, worker_count)
        self._poll_interval = max(0.1, poll_interval)
        self._retry_base_delay = max(0.0, retry_base_delay)
        self._retry_max_delay = max(0.0, retry_max_delay)
        self._stop_event = asyncio.Event()
        self._workers: list[asyncio.Task[None]] = []

    @property
    def repository(self) -> JobRepository:
        """底层任务仓储."""
        return self._repository

    async def submit(
        self,
        kind: str,
        payload: dict[str, Any],
        *,
        max_attempts: int = 3,
    ) -> JobInfo:
        """提交任务."""
        job = await self._repository.create(kind, payload, max_attempts=max_attempts)
        return JobInfo.model_validate(job)

    async def get(self, job_id: str) -> JobInfo | None:
        """查询任务."""
        job = await self._repository.get(job_id)
        return JobInfo.model_validate(job) if job is not None else None

    async def list_jobs(
        self,
        *,
        status: str | None = None,
        kind: str | None = None,
        limit: int = 50,
    ) -> list[JobInfo]:
        """列出任务."""
        jobs = await self._repository.list_jobs(status=status, kind=kind, limit=limit)
        return [JobInfo.model_validate(job) for job in jobs]

    async def cancel(self, job_id: str) -> bool:
        """取消任务."""
        return await self._repository.cancel(job_id)

    async def run_once(self) -> int:
        """处理当前所有 pending 任务, 返回处理数量."""
        await self._repository.recover_running()
        processed = 0
        while True:
            job = await self._repository.claim_next()
            if job is None:
                return processed
            await self._execute(job, apply_backoff=False)
            processed += 1

    async def run_forever(self) -> None:
        """启动 Worker 并阻塞到 stop() 被调用."""
        await self._repository.recover_running()
        self._stop_event.clear()
        self._workers = [
            asyncio.create_task(self._worker_loop(), name=f"pk-worker-{index}")
            for index in range(self._worker_count)
        ]
        logger.info("任务 Worker 已启动: %s", self._worker_count)
        try:
            await self._stop_event.wait()
        finally:
            for worker in self._workers:
                worker.cancel()
            await asyncio.gather(*self._workers, return_exceptions=True)
            self._workers.clear()
            logger.info("任务 Worker 已停止")

    async def stop(self) -> None:
        """请求 Worker 停止."""
        self._stop_event.set()

    async def _worker_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                job = await self._repository.claim_next()
            except Exception:
                logger.exception("领取任务失败")
                await self._sleep()
                continue
            if job is None:
                await self._sleep()
                continue
            await self._execute(job)

    async def _sleep(self) -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(
                self._stop_event.wait(),
                timeout=self._poll_interval,
            )

    def _compute_retry_delay(self, attempts: int) -> float:
        if self._retry_base_delay <= 0:
            return 0.0
        delay = float(self._retry_base_delay * (2 ** max(0, attempts)))
        if self._retry_max_delay > 0:
            return min(self._retry_max_delay, delay)
        return delay

    async def _execute(self, job: Job, *, apply_backoff: bool = True) -> None:
        handler = self._handlers.get(job.kind)
        if handler is None:
            await self._repository.mark_failed(
                job.id,
                f"未知任务类型: {job.kind}",
                retryable=False,
            )
            return

        last_progress = -1.0

        async def _progress(value: float, message: str | None = None) -> None:
            # 进度只前进不后退, 避免并发上报导致回退
            nonlocal last_progress
            if value < last_progress:
                return
            last_progress = value
            await self._repository.update_progress(job.id, value, message=message)

        async def _is_cancelled() -> bool:
            return await self._repository.is_cancelled(job.id)

        context = JobContext(job.id, _progress, _is_cancelled, submit_job=self.submit)
        try:
            if await context.cancelled():
                return
            result = await handler(job.payload or {}, context)
            await self._repository.mark_succeeded(job.id, result)
        except asyncio.CancelledError:
            logger.info("任务被中断: %s", job.id)
            raise
        except Exception as exc:
            logger.exception("任务执行失败: %s", job.id)
            delay = self._compute_retry_delay(job.attempts) if apply_backoff else 0.0
            retry = await self._repository.mark_failed(
                job.id,
                str(exc),
                retryable=True,
                retry_delay=delay,
            )
            logger.info("任务 %s %s", job.id, "将重试" if retry else "已失败")
