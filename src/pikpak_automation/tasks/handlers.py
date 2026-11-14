"""内置任务处理器."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..adapters.pikpak.client import PikPakClient
from ..adapters.pikpak.executor import CommandExecutor
from ..core.config import Settings
from ..services.transfer_service import TransferService
from .models import JobContext, JobHandler


def build_transfer_service(settings: Settings) -> TransferService:
    """按配置构建传输服务."""
    executor = CommandExecutor(executable=settings.pikpak_cli_path)
    client = PikPakClient(executor, timeout=settings.pikpak_timeout)
    return TransferService(client)


def build_builtin_handlers(
    settings: Settings,
    *,
    service_factory: Callable[[], TransferService] | None = None,
) -> dict[str, JobHandler]:
    """构建 upload/download 任务处理器."""
    factory = service_factory or (lambda: build_transfer_service(settings))

    async def upload(
        payload: dict[str, Any],
        context: JobContext,
    ) -> dict[str, Any]:
        path = payload.get("path")
        if not isinstance(path, str) or not path:
            raise ValueError("上传任务缺少 path")
        if await context.cancelled():
            return {"cancelled": True}

        await context.report_progress(0.05, "开始上传")
        service = factory()
        result = await asyncio.to_thread(
            service.upload,
            Path(path),
            parent_id=str(payload.get("parent_id") or ""),
            name=payload.get("name"),
            wait=True,
            parallel=int(payload.get("parallel", 3)),
            part_size=payload.get("part_size"),
            timeout=None,
        )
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

        await context.report_progress(0.05, "开始下载")
        service = factory()
        paths = await asyncio.to_thread(
            service.download,
            file_id,
            output=payload.get("output"),
            parallel=int(payload.get("parallel", 8)),
            timeout=None,
        )
        await context.report_progress(1.0, "下载完成")
        return {"paths": [str(path) for path in paths]}

    return {"upload": upload, "download": download}
