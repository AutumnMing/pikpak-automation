"""内置任务处理器."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..adapters.pikpak.client import PikPakClient
from ..adapters.pikpak.executor import CommandExecutor
from ..adapters.pikpak.progress import ProgressUpdate
from ..core.config import Settings
from ..services.transfer_service import TransferCancelled, TransferService
from .models import JobContext, JobHandler

logger = logging.getLogger(__name__)

# 取消轮询间隔, 也是检查任务是否被取消的最大延迟
_CANCEL_POLL_INTERVAL = 0.5


def build_transfer_service(
    settings: Settings,
    *,
    profile: str | None = None,
) -> TransferService:
    """按配置与 profile 构建传输服务."""
    profile_dir = settings.resolve_profile_dir(profile)
    env: dict[str, str] | None = None
    if profile_dir is not None:
        profile_dir.mkdir(parents=True, exist_ok=True)
        env = {"PIKPAK_DIR": str(profile_dir)}
    executor = CommandExecutor(executable=settings.pikpak_cli_path, env=env)
    client = PikPakClient(executor, timeout=settings.pikpak_timeout)
    return TransferService(client)


def build_builtin_handlers(
    settings: Settings,
    *,
    service_factory: Callable[[], TransferService] | None = None,
) -> dict[str, JobHandler]:
    """构建 upload/download 任务处理器."""

    def get_service(payload: dict[str, Any]) -> TransferService:
        if service_factory is not None:
            return service_factory()
        raw_profile = payload.get("profile")
        if raw_profile is not None and not isinstance(raw_profile, str):
            raise ValueError("任务 payload.profile 必须是字符串")
        return build_transfer_service(settings, profile=raw_profile)

    async def upload(
        payload: dict[str, Any],
        context: JobContext,
    ) -> dict[str, Any]:
        path = payload.get("path")
        if not isinstance(path, str) or not path:
            raise ValueError("上传任务缺少 path")
        if await context.cancelled():
            return {"cancelled": True}

        await context.report_progress(0.0, "开始上传")
        service = get_service(payload)

        def call(
            report: Callable[[ProgressUpdate], None],
            cancel_event: threading.Event,
        ) -> Any:
            return service.upload_with_progress(
                Path(path),
                parent_id=str(payload.get("parent_id") or ""),
                name=payload.get("name"),
                wait=True,
                parallel=int(payload.get("parallel", 3)),
                part_size=payload.get("part_size"),
                on_progress=report,
                cancel_event=cancel_event,
            )

        try:
            result = await _run_streaming(call, context, label="上传")
        except TransferCancelled:
            return {"cancelled": True}
        await context.report_progress(1.0, "上传完成")
        return result.model_dump()

    async def download(
        payload: dict[str, Any],
        context: JobContext,
    ) -> dict[str, Any]:
        file_id = payload.get("file_id")
        if not isinstance(file_id, str) or not file_id:
            raise ValueError("下载任务缺少 file_id")
        if await context.cancelled():
            return {"cancelled": True}

        await context.report_progress(0.0, "开始下载")
        service = get_service(payload)

        def call(
            report: Callable[[ProgressUpdate], None],
            cancel_event: threading.Event,
        ) -> Any:
            return service.download_with_progress(
                file_id,
                output=payload.get("output"),
                parallel=int(payload.get("parallel", 8)),
                on_progress=report,
                cancel_event=cancel_event,
            )

        try:
            paths = await _run_streaming(call, context, label="下载")
        except TransferCancelled:
            return {"cancelled": True}
        await context.report_progress(1.0, "下载完成")
        return {"paths": [str(path) for path in paths]}

    return {"upload": upload, "download": download}


async def _run_streaming[T](
    call: Callable[[Callable[[ProgressUpdate], None], threading.Event], T],
    context: JobContext,
    *,
    label: str,
) -> T:
    """在线程中执行流式传输, 把进度与取消信号接到任务上下文.

    CLI 调用是阻塞的, 因此放在 to_thread 中执行; 进度通过线程安全的队列
    回到事件循环, 保证写库顺序; 取消由后台协程轮询后置位 threading.Event。
    """
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[ProgressUpdate | None] = asyncio.Queue()
    cancel_event = threading.Event()
    last_reported = 0.0

    def report(update: ProgressUpdate) -> None:
        # 从工作线程投递到事件循环, 避免直接访问异步资源
        loop.call_soon_threadsafe(queue.put_nowait, update)

    async def drain() -> None:
        nonlocal last_reported
        while True:
            update = await queue.get()
            if update is None:
                return
            if update.progress <= last_reported:
                continue
            last_reported = update.progress
            await context.report_progress(
                update.progress,
                f"{label}中 {update.progress:.0%}",
            )

    async def watch_cancel() -> None:
        try:
            while not cancel_event.is_set():
                if await context.cancelled():
                    cancel_event.set()
                    return
                await asyncio.sleep(_CANCEL_POLL_INTERVAL)
        except asyncio.CancelledError:
            raise
        except Exception:
            # 检查取消失败不应影响任务本身
            logger.exception("检查任务取消状态失败")

    drain_task = asyncio.create_task(drain())
    watch_task = asyncio.create_task(watch_cancel())
    try:
        return await asyncio.to_thread(call, report, cancel_event)
    finally:
        watch_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await watch_task
        loop.call_soon_threadsafe(queue.put_nowait, None)
        await drain_task
