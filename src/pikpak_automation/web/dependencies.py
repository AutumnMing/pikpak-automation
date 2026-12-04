"""Web UI 依赖注入."""

from __future__ import annotations

from importlib.resources import as_file, files
from typing import cast

from fastapi import Request
from fastapi.templating import Jinja2Templates

from ..adapters.pikpak.client import PikPakClient
from ..core.config import Settings, get_settings
from ..services import AuthService
from ..services.file_service import FileService
from ..storage.catalog_repository import CatalogRepository
from ..storage.repository import JobRepository


def get_templates(request: Request) -> Jinja2Templates:
    """获取挂载在 app.state 上的 Jinja2Templates 实例."""
    return cast(Jinja2Templates, request.app.state.templates)


def get_web_settings(request: Request) -> Settings:
    """获取当前应用配置."""
    settings = getattr(request.app.state, "settings", None)
    if isinstance(settings, Settings):
        return settings
    return get_settings()


def get_web_repository(request: Request) -> JobRepository:
    """获取任务仓库."""
    return cast(JobRepository, request.app.state.repository)


def get_web_catalog_repository(request: Request) -> CatalogRepository:
    """获取本地索引仓库."""
    return cast(CatalogRepository, request.app.state.catalog_repository)


def get_pikpak_client(request: Request) -> PikPakClient:
    """构造同步 PikPakClient (供 run_in_threadpool 调用)."""
    from ..cli.common import build_client

    settings = get_web_settings(request)
    return build_client(settings)


def get_file_service(request: Request) -> FileService:
    """构造同步 FileService (供 run_in_threadpool 调用)."""
    from ..cli.common import build_client

    settings = get_web_settings(request)
    return FileService(build_client(settings))


def get_auth_service(request: Request) -> AuthService:
    """构造同步 AuthService (供 run_in_threadpool 调用)."""
    from ..cli.common import build_auth_service

    settings = get_web_settings(request)
    return build_auth_service(settings)


def create_templates() -> Jinja2Templates:
    """通过 importlib.resources 定位模板目录并创建 Jinja2Templates."""
    template_ref = files("pikpak_automation.web") / "templates"
    with as_file(template_ref) as template_dir:
        return Jinja2Templates(directory=str(template_dir))
