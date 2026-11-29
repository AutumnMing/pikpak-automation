"""HTTP API 的依赖项."""

from __future__ import annotations

import secrets

from fastapi import Header, HTTPException, Request, status

from ..storage.catalog_repository import CatalogRepository
from ..storage.repository import JobRepository


async def require_api_key(
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> None:
    """校验 X-API-Key; 未配置 API Key 时拒绝服务而不是放行."""
    expected = getattr(request.app.state.settings, "api_key", None)
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="服务端未配置 API Key, 请在配置中设置 PIKPAK_AUTOMATION_API_KEY",
        )
    if x_api_key is None or not secrets.compare_digest(x_api_key, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="API Key 无效",
            headers={"WWW-Authenticate": "ApiKey"},
        )


def get_repository(request: Request) -> JobRepository:
    """取出 lifespan 中创建的任务仓储."""
    repository = getattr(request.app.state, "repository", None)
    if repository is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="任务数据库未就绪",
        )
    return repository


def get_catalog_repository(request: Request) -> CatalogRepository:
    """取出 lifespan 中创建的本地索引仓储."""
    repository = getattr(request.app.state, "catalog_repository", None)
    if repository is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="本地索引数据库未就绪",
        )
    return repository
