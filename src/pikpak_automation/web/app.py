"""挂载 Web UI 静态资源、模板、路由与安全中间件."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from .dependencies import create_templates
from .routes import router as web_router
from .security import LocalOnlyMiddleware


def mount_web(app: FastAPI) -> None:
    """将本机 Web UI 挂载到现有 FastAPI 应用."""
    app.state.templates = create_templates()
    app.mount(
        "/static",
        StaticFiles(packages=[("pikpak_automation.web", "static")]),
        name="static",
    )
    app.include_router(web_router)
    app.add_middleware(LocalOnlyMiddleware)
