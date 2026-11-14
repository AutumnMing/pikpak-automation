"""FastAPI 应用工厂."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from ..core.config import Settings, get_settings
from ..storage.database import Database
from ..storage.repository import JobRepository
from .routes import router
from .schemas import HealthResult


def create_app(settings: Settings | None = None) -> FastAPI:
    """构建 API 应用, 任务数据库随 lifespan 初始化与释放."""
    resolved = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        database = Database(resolved.database_url)
        await database.init()
        app.state.repository = JobRepository(database.session_factory)
        try:
            yield
        finally:
            await database.dispose()

    app = FastAPI(
        title="pikpak-automation API",
        version="0.1.0",
        description="本地任务提交、查询与取消接口。不做 HTTP 文件上传。",
        lifespan=lifespan,
    )
    app.state.settings = resolved

    @app.get("/health", response_model=HealthResult)
    async def health() -> HealthResult:
        """健康检查, 不需要 API Key."""
        return HealthResult(status="ok", app=resolved.app_name)

    app.include_router(router)
    return app
