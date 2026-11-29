"""HTTP API 的请求与响应模型."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from ..core.config import validate_profile_name


class JobSubmitRequest(BaseModel):
    """提交本地异步任务的请求体."""

    kind: Literal["upload", "download", "compress", "catalog_sync"]
    payload: dict[str, Any] = Field(default_factory=dict)
    max_attempts: int = Field(default=3, ge=1, le=10)

    @model_validator(mode="after")
    def _check_payload(self) -> JobSubmitRequest:
        if self.kind == "upload":
            path = self.payload.get("path")
            if not isinstance(path, str) or not path:
                raise ValueError("upload 任务需要非空 payload.path")
        elif self.kind == "download":
            file_id = self.payload.get("file_id")
            if not isinstance(file_id, str) or not file_id:
                raise ValueError("download 任务需要非空 payload.file_id")
        elif self.kind == "compress":
            source_dir = self.payload.get("source_dir")
            if not isinstance(source_dir, str) or not source_dir:
                raise ValueError("compress 任务需要非空 payload.source_dir")
            if "password" in self.payload:
                raise ValueError("compress 任务 payload 不允许包含明文 password")
        else:
            target = self.payload.get("target")
            if target is not None and not isinstance(target, str):
                raise ValueError("catalog_sync 任务 payload.target 必须是字符串")
        profile = self.payload.get("profile")
        if profile is not None:
            if not isinstance(profile, str) or not profile:
                raise ValueError("payload.profile 必须是非空字符串")
            validate_profile_name(profile)
        return self


class CancelResult(BaseModel):
    """取消任务的响应."""

    cancelled: bool
    job_id: str


class HealthResult(BaseModel):
    """健康检查响应."""

    status: str
    app: str
