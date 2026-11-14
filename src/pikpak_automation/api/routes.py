"""任务相关的 HTTP 路由."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status

from ..storage.repository import JobRepository
from ..tasks.models import JobInfo, JobStatus
from .dependencies import get_repository, require_api_key
from .schemas import CancelResult, JobSubmitRequest

router = APIRouter(
    prefix="/api/v1",
    tags=["jobs"],
    dependencies=[Depends(require_api_key)],
)

RepositoryDep = Annotated[JobRepository, Depends(get_repository)]

_TERMINAL_STATUSES = {
    JobStatus.SUCCEEDED.value,
    JobStatus.FAILED.value,
    JobStatus.CANCELLED.value,
}


@router.post("/jobs", response_model=JobInfo, status_code=status.HTTP_202_ACCEPTED)
async def submit_job(body: JobSubmitRequest, repository: RepositoryDep) -> JobInfo:
    """提交 upload/download 任务, 由本地 Worker 异步执行."""
    job = await repository.create(
        body.kind,
        body.payload,
        max_attempts=body.max_attempts,
    )
    return JobInfo.model_validate(job)


@router.get("/jobs", response_model=list[JobInfo])
async def list_jobs(
    repository: RepositoryDep,
    status_filter: Annotated[str | None, Query(alias="status")] = None,
    kind: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[JobInfo]:
    """按状态与类型列出任务."""
    jobs = await repository.list_jobs(status=status_filter, kind=kind, limit=limit)
    return [JobInfo.model_validate(job) for job in jobs]


@router.get("/jobs/{job_id}", response_model=JobInfo)
async def get_job(job_id: str, repository: RepositoryDep) -> JobInfo:
    """查询单个任务的状态与进度."""
    job = await repository.get(job_id)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="任务不存在")
    return JobInfo.model_validate(job)


@router.post("/jobs/{job_id}/cancel", response_model=CancelResult)
async def cancel_job(job_id: str, repository: RepositoryDep) -> CancelResult:
    """取消 pending 或 running 任务."""
    job = await repository.get(job_id)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="任务不存在")
    if job.status in _TERMINAL_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"任务已结束, 当前状态: {job.status}",
        )
    if not await repository.cancel(job_id):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="任务无法取消")
    return CancelResult(cancelled=True, job_id=job_id)
