"""异步任务模型与执行上下文."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class JobKind(StrEnum):
    """内置任务类型."""

    UPLOAD = "upload"
    DOWNLOAD = "download"
    COMPRESS = "compress"
    CATALOG_SYNC = "catalog_sync"
    TASK_IMPORT = "task_import"
    SOURCE_FETCH = "source_fetch"
    SOURCE_SYNC = "source_sync"


class JobStatus(StrEnum):
    """任务状态."""

    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class JobInfo(BaseModel):
    """对外展示的任务信息."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    kind: str
    status: JobStatus
    payload: dict[str, Any] = Field(default_factory=dict)
    result: dict[str, Any] | None = None
    error: str | None = None
    message: str | None = None
    progress: float = 0.0
    attempts: int = 0
    max_attempts: int = 3
    next_run_at: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None


class ScheduleInfo(BaseModel):
    """对外展示的 Cron 调度信息."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    kind: str
    payload: dict[str, Any] = Field(default_factory=dict)
    cron: str
    enabled: bool = True
    created_at: datetime | None = None
    updated_at: datetime | None = None


ProgressCallback = Callable[[float, str | None], Awaitable[None]]
CancelCheck = Callable[[], Awaitable[bool]]
SubmitJobCallback = Callable[..., Awaitable[JobInfo]]


class JobContext:
    """传递给任务处理器的最小上下文."""

    def __init__(
        self,
        job_id: str,
        progress: ProgressCallback,
        is_cancelled: CancelCheck,
        submit_job: SubmitJobCallback | None = None,
    ) -> None:
        self.job_id = job_id
        self._progress = progress
        self._is_cancelled = is_cancelled
        self._submit_job = submit_job

    async def report_progress(
        self,
        progress: float,
        message: str | None = None,
    ) -> None:
        """上报进度, 范围 0-1."""
        await self._progress(max(0.0, min(1.0, progress)), message)

    async def cancelled(self) -> bool:
        """检查任务是否已被取消."""
        return await self._is_cancelled()

    async def submit_job(
        self,
        kind: str,
        payload: dict[str, Any],
        *,
        max_attempts: int = 3,
    ) -> JobInfo:
        """派生子任务."""
        if self._submit_job is None:
            raise RuntimeError("当前任务上下文不支持派生子任务")
        return await self._submit_job(kind, payload, max_attempts=max_attempts)


JobHandler = Callable[[dict[str, Any], JobContext], Awaitable[dict[str, Any]]]
