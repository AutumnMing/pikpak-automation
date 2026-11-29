"""Worker 与 HTTP API 运行时命令."""

from __future__ import annotations

import asyncio
from typing import Annotated

import typer

from ...core.config import Settings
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
    app.command()(serve)


def serve(
    port: Annotated[
        int,
        typer.Option("--port", help="监听端口, 默认 8765"),
    ] = 8765,
    no_browser: Annotated[
        bool,
        typer.Option("--no-browser", help="不自动打开浏览器"),
    ] = False,
    workers: Annotated[
        int | None,
        typer.Option("--workers", help="内嵌 Worker 数量"),
    ] = None,
    no_worker: Annotated[
        bool,
        typer.Option("--no-worker", help="仅启动 Web UI, 不启动内嵌 Worker"),
    ] = False,
) -> None:
    """启动本机 Web UI、内嵌 Worker 与 Cron 调度。"""
    import socket

    with common.command_errors():
        settings = common.get_settings()
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            if sock.connect_ex(("127.0.0.1", port)) == 0:
                typer.secho(
                    f"端口 {port} 已被占用，请使用 --port 指定其他端口",
                    fg=typer.colors.RED,
                    err=True,
                )
                raise typer.Exit(code=1)
        try:
            asyncio.run(
                _serve(
                    settings,
                    port=port,
                    workers=workers if workers is not None else settings.worker_concurrency,
                    open_browser=not no_browser,
                    run_worker=not no_worker,
                )
            )
        except OSError as exc:
            typer.secho(
                f"无法在 127.0.0.1:{port} 启动 Web UI（端口可能已被占用）: {exc}",
                fg=typer.colors.RED,
                err=True,
            )
            raise typer.Exit(code=1) from None
        except KeyboardInterrupt:
            typer.secho("Web UI 已停止", fg=typer.colors.YELLOW, err=True)
            raise typer.Exit(code=130) from None


async def _serve(
    settings: Settings,
    *,
    port: int,
    workers: int,
    open_browser: bool,
    run_worker: bool,
) -> None:
    import webbrowser

    import uvicorn

    from ...api import create_app

    config = uvicorn.Config(
        create_app(settings, enable_web=True),
        host="127.0.0.1",
        port=port,
        log_config=None,
    )
    server = uvicorn.Server(config)
    tasks: list[asyncio.Task[object]] = [asyncio.create_task(server.serve())]
    if run_worker:
        tasks.append(asyncio.create_task(_run_worker(settings, workers, False, 1.0)))

    async def _open_browser_when_ready() -> None:
        while not server.started:
            if server.should_exit:
                return
            await asyncio.sleep(0.05)
        webbrowser.open(f"http://127.0.0.1:{port}")

    browser_task: asyncio.Task[None] | None = None
    if open_browser:
        browser_task = asyncio.create_task(_open_browser_when_ready())

    typer.secho(
        f"Web UI 已启动: http://127.0.0.1:{port}  (Ctrl+C 停止)",
        fg=typer.colors.GREEN,
    )
    try:
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        server.should_exit = True
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for task in done:
            exc = task.exception()
            if exc is not None:
                raise exc
    except BaseException:
        server.should_exit = True
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    finally:
        if browser_task is not None and not browser_task.done():
            browser_task.cancel()
            await asyncio.gather(browser_task, return_exceptions=True)


async def _run_worker(
    settings: Settings,
    workers: int | None,
    once: bool,
    poll_interval: float,
) -> int | None:
    async with common.job_repository(settings) as repository:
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
