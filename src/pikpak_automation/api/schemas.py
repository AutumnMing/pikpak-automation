"""HTTP API 的请求与响应模型."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


class JobSubmitRequest(BaseModel):
    """提交本地异步任务的请求体."""

    kind: Literal["upload", "download"]
    payload: dict[str, Any] = Field(default_factory=dict)
    max_attempts: int = Field(default=3, ge=1, le=10)

    @model_validator(mode="after")
    def _check_payload(self) -> JobSubmitRequest:
        if self.kind == "upload":
            path = self.payload.get("path")
            if not isinstance(path, str) or not path:
                raise ValueError("upload 任务需要非空 payload.path")
        else:
            file_id = self.payload.get("file_id")
            if not isinstance(file_id, str) or not file_id:
                raise ValueError("download 任务需要非空 payload.file_id")
        return self


class CancelResult(BaseModel):
    """取消任务的响应."""

    cancelled: bool
    job_id: str


class HealthResult(BaseModel):
    """健康检查响应."""

    status: str
    app: str
