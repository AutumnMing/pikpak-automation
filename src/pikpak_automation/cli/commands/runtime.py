"""Worker 与 HTTP API 运行时命令."""

from __future__ import annotations

import asyncio
from typing import Annotated

import typer

from ...core.config import Settings
from ...storage import Database, JobRepository
from ...tasks import JobScheduler, TaskManager, build_builtin_handlers
from .. import common


def worker(
    workers: Annotated[
        int | None,
        typer.Option("--workers", help="Worker 数量"),
    ] = None,
    once: Annotated[
        bool,
        typer.Option("--once", help="处理完当前任务后退出"),
    ] = False,
    poll_interval: Annotated[
        float,
        typer.Option("--poll-interval", help="空闲轮询间隔秒数"),
    ] = 1.0,
) -> None:
    """启动本地异步任务 Worker 和已配置的 Cron 调度。"""
    with common.command_errors():
        try:
            asyncio.run(_run_worker(common.get_settings(), workers, once, poll_interval))
        except KeyboardInterrupt:
            typer.secho("Worker 已停止", fg=typer.colors.YELLOW, err=True)
            raise typer.Exit(code=130) from None


def api(
    host: Annotated[
        str | None,
        typer.Option("--host", help="绑定地址, 默认使用配置 api_host"),
    ] = None,
    port: Annotated[
        int | None,
        typer.Option("--port", help="监听端口, 默认使用配置 api_port"),
    ] = None,
) -> None:
    """启动最小 HTTP API（health + 任务提交/查询/取消）。"""
    with common.command_errors():
        settings = common.get_settings()
        if not settings.api_key:
            raise ValueError("未配置 api_key: 请设置 PIKPAK_AUTOMATION_API_KEY 后重试")

        import uvicorn

        from ...api import create_app

        bind_host = host or settings.api_host
        bind_port = port or settings.api_port
        typer.secho(
            f"API 已启动: http://{bind_host}:{bind_port}  (Ctrl+C 停止)",
            fg=typer.colors.GREEN,
        )
        uvicorn.run(
            create_app(settings),
            host=bind_host,
            port=bind_port,
            log_config=None,
        )


def register(app: typer.Typer) -> None:
    """注册运行时命令到根 Typer 应用."""
    app.command()(worker)
    app.command()(api)


async def _run_worker(
    settings: Settings,
    workers: int | None,
    once: bool,
    poll_interval: float,
) -> int | None:
    database = Database(settings.database_url)
    await database.init()
    try:
        repository = JobRepository(database.session_factory)
        manager = TaskManager(
            repository,
            build_builtin_handlers(settings),
            worker_count=workers or settings.worker_concurrency,
            poll_interval=poll_interval,
        )
        if once:
            processed = await manager.run_once()
            typer.echo(f"已处理任务：{processed} 个")
            return processed

        schedules = await repository.list_schedules(enabled=True)
        scheduler: JobScheduler | None = None
        if schedules:
            scheduler = JobScheduler(manager)
            for schedule in schedules:
                scheduler.add_cron_job(
                    job_id=schedule.id,
                    kind=schedule.kind,
                    payload=schedule.payload,
                    cron=schedule.cron,
                )
            scheduler.start()
            typer.echo(f"已加载 Cron 任务：{len(schedules)} 个 (UTC)")

        typer.secho("Worker 已启动，按 Ctrl+C 停止", fg=typer.colors.GREEN)
        try:
            await manager.run_forever()
        finally:
            if scheduler is not None:
                scheduler.shutdown(wait=False)
        return None
    finally:
        await database.dispose()
