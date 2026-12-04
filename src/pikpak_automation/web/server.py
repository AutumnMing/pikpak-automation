"""本机 Web UI 与内嵌 Worker/Cron 服务装配辅助."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import TYPE_CHECKING

from ..core.config import Settings
from ..storage import Database, JobRepository
from ..tasks import JobScheduler, TaskManager, build_builtin_handlers

if TYPE_CHECKING:
    import uvicorn


async def run_embedded_worker(
    settings: Settings,
    *,
    workers: int | None = None,
    once: bool = False,
    poll_interval: float = 1.0,
    on_once_complete: Callable[[int], None] | None = None,
    on_schedules_loaded: Callable[[int], None] | None = None,
    on_worker_started: Callable[[], None] | None = None,
) -> int | None:
    """运行内嵌异步任务 Worker 与已启用的 Cron 调度."""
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
            if on_once_complete is not None:
                on_once_complete(processed)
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
            if on_schedules_loaded is not None:
                on_schedules_loaded(len(schedules))

        if on_worker_started is not None:
            on_worker_started()
        try:
            await manager.run_forever()
        finally:
            if scheduler is not None:
                scheduler.shutdown(wait=False)
        return None
    finally:
        await database.dispose()


def create_uvicorn_server(
    settings: Settings,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
) -> uvicorn.Server:
    """构建挂载了 Web UI 的 Uvicorn Server 实例."""
    import uvicorn

    from ..api import create_app

    config = uvicorn.Config(
        create_app(settings, enable_web=True),
        host=host,
        port=port,
        log_config=None,
    )
    return uvicorn.Server(config)


async def serve_web_stack(
    settings: Settings,
    *,
    port: int,
    workers: int,
    run_worker: bool = True,
    host: str = "127.0.0.1",
    on_server_created: Callable[[uvicorn.Server], None] | None = None,
    on_ready: Callable[[], object] | None = None,
    on_schedules_loaded: Callable[[int], None] | None = None,
    on_worker_started: Callable[[], None] | None = None,
) -> None:
    """并发运行本机 FastAPI Web UI 与可选的内嵌 Worker/Cron."""
    server = create_uvicorn_server(settings, host=host, port=port)
    if on_server_created is not None:
        on_server_created(server)

    tasks: list[asyncio.Task[object]] = [asyncio.create_task(server.serve())]
    if run_worker:
        tasks.append(
            asyncio.create_task(
                run_embedded_worker(
                    settings,
                    workers=workers,
                    once=False,
                    poll_interval=1.0,
                    on_schedules_loaded=on_schedules_loaded,
                    on_worker_started=on_worker_started,
                )
            )
        )

    async def _wait_until_ready() -> None:
        while not server.started:
            if server.should_exit:
                return
            await asyncio.sleep(0.05)
        if on_ready is not None:
            on_ready()

    ready_task: asyncio.Task[None] | None = None
    if on_ready is not None:
        ready_task = asyncio.create_task(_wait_until_ready())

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
        if ready_task is not None and not ready_task.done():
            ready_task.cancel()
            await asyncio.gather(ready_task, return_exceptions=True)


__all__ = [
    "create_uvicorn_server",
    "run_embedded_worker",
    "serve_web_stack",
]
