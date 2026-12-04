"""Worker 与 HTTP API 运行时命令."""

from __future__ import annotations

import asyncio
from typing import Annotated

import typer

from ...core.config import Settings
from ...web.server import run_embedded_worker, serve_web_stack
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


def gui(
    workers: Annotated[
        int | None,
        typer.Option("--workers", help="内嵌 Worker 数量"),
    ] = None,
    no_worker: Annotated[
        bool,
        typer.Option("--no-worker", help="仅启动桌面窗口与 Web UI, 不启动内嵌 Worker"),
    ] = False,
    profile: Annotated[
        str | None,
        typer.Option("--profile", help="多账号 profile 名称（隔离 PIKPAK_DIR）"),
    ] = None,
    debug: Annotated[
        bool,
        typer.Option("--debug", help="启用 pywebview 调试模式"),
    ] = False,
) -> None:
    """启动原生桌面 GUI 客户端（内嵌 Web UI、Worker 与系统托盘）。"""
    from ...core.config import validate_profile_name
    from ...gui.app import run_gui
    from ...gui.tray import GuiDependencyError

    with common.command_errors():
        if profile is not None:
            validate_profile_name(profile)
            common.set_active_profile(profile)
        settings = common.get_settings()
        active_profile = profile if profile is not None else common.get_active_profile()
        if active_profile is not None:
            settings = settings.model_copy(update={"default_profile": active_profile})
        try:
            run_gui(
                settings,
                workers=workers,
                run_worker=not no_worker,
                debug=debug,
            )
        except GuiDependencyError as exc:
            typer.secho(f"错误：{exc}", fg=typer.colors.RED, err=True)
            raise typer.Exit(code=1) from exc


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

    typer.secho(
        f"Web UI 已启动: http://127.0.0.1:{port}  (Ctrl+C 停止)",
        fg=typer.colors.GREEN,
    )
    on_ready = (lambda: webbrowser.open(f"http://127.0.0.1:{port}")) if open_browser else None
    await serve_web_stack(
        settings,
        port=port,
        workers=workers,
        run_worker=run_worker,
        on_ready=on_ready,
        on_schedules_loaded=lambda count: typer.echo(f"已加载 Cron 任务：{count} 个 (UTC)"),
        on_worker_started=lambda: typer.secho(
            "Worker 已启动，按 Ctrl+C 停止", fg=typer.colors.GREEN
        ),
    )


async def _run_worker(
    settings: Settings,
    workers: int | None,
    once: bool,
    poll_interval: float,
) -> int | None:
    return await run_embedded_worker(
        settings,
        workers=workers,
        once=once,
        poll_interval=poll_interval,
        on_once_complete=lambda processed: typer.echo(f"已处理任务：{processed} 个"),
        on_schedules_loaded=lambda count: typer.echo(f"已加载 Cron 任务：{count} 个 (UTC)"),
        on_worker_started=lambda: typer.secho(
            "Worker 已启动，按 Ctrl+C 停止", fg=typer.colors.GREEN
        ),
    )
