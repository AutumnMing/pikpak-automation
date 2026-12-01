"""内置任务处理器."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

from ..adapters.pikpak.client import PikPakClient
from ..adapters.pikpak.executor import CommandExecutor
from ..adapters.pikpak.progress import ProgressUpdate
from ..adapters.sevenzip.runner import SevenZipCancelled, SevenZipRunner
from ..core.config import Settings
from ..services.catalog_service import CatalogService, CatalogSyncCancelled
from ..services.compress_service import CompressService, delete_local_path
from ..services.library_service import LibraryService
from ..services.transfer_service import TransferCancelled, TransferService
from ..storage import CatalogRepository, Database
from .models import JobContext, JobHandler, JobKind

logger = logging.getLogger(__name__)

# 取消轮询间隔, 也是检查任务是否被取消的最大延迟
_CANCEL_POLL_INTERVAL = 0.5
_MAX_RUNNING_PROGRESS = 0.99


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


def build_compress_service(settings: Settings) -> CompressService:
    """按配置构建本地批量压缩服务."""
    runner = SevenZipRunner(executable=settings.sevenzip_path)
    return CompressService(runner)


def build_builtin_handlers(
    settings: Settings,
    *,
    service_factory: Callable[[], TransferService] | None = None,
    compress_service_factory: Callable[[], CompressService] | None = None,
    catalog_service_factory: Callable[[str | None], CatalogService] | None = None,
    library_service_factory: Callable[[str | None], LibraryService] | None = None,
) -> dict[str, JobHandler]:
    """构建 upload/download/compress/catalog_sync 任务处理器."""

    def get_service(payload: dict[str, Any]) -> TransferService:
        if service_factory is not None:
            return service_factory()
        raw_profile = payload.get("profile")
        if raw_profile is not None and not isinstance(raw_profile, str):
            raise ValueError("任务 payload.profile 必须是字符串")
        return build_transfer_service(settings, profile=raw_profile)

    def get_compress_service() -> CompressService:
        if compress_service_factory is not None:
            return compress_service_factory()
        return build_compress_service(settings)

    async def upload(
        payload: dict[str, Any],
        context: JobContext,
    ) -> dict[str, Any]:
        raw_paths = payload.get("paths")
        raw_path = payload.get("path")
        paths = _normalize_upload_paths(raw_path, raw_paths)
        if await context.cancelled():
            return {"cancelled": True}

        await context.report_progress(0.0, "开始上传")
        service = get_service(payload)
        parent_id = str(payload.get("parent_id") or "")
        name = payload.get("name")
        parallel = int(payload.get("parallel", 3))
        part_size = payload.get("part_size")

        def call(
            report: Callable[[ProgressUpdate], None],
            cancel_event: threading.Event,
        ) -> list[Any]:
            total = len(paths)
            results: list[Any] = []
            for index, item_path in enumerate(paths):
                if cancel_event.is_set():
                    raise TransferCancelled("上传已取消")

                def _item_progress(
                    update: ProgressUpdate,
                    *,
                    _idx: int = index,
                    _total: int = total,
                ) -> None:
                    overall = (_idx + update.progress) / _total
                    report(
                        ProgressUpdate(
                            progress=min(overall, _MAX_RUNNING_PROGRESS),
                            message=update.message,
                        )
                    )

                res = service.upload_with_progress(
                    item_path,
                    parent_id=parent_id,
                    name=name if total == 1 else None,
                    wait=True,
                    parallel=parallel,
                    part_size=part_size,
                    on_progress=_item_progress if total > 1 else report,
                    cancel_event=cancel_event,
                )
                results.append(res)
            return results

        try:
            results = await _run_streaming(call, context, label="上传")
        except TransferCancelled:
            return {"cancelled": True}

        _cleanup_paths_after_upload(payload.get("cleanup_paths"))
        await context.report_progress(1.0, "上传完成")
        if len(paths) == 1 and raw_paths is None:
            return dict(results[0].model_dump())
        return {"files": [res.model_dump() for res in results]}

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

    async def compress(
        payload: dict[str, Any],
        context: JobContext,
    ) -> dict[str, Any]:
        source_dir = payload.get("source_dir")
        if not isinstance(source_dir, str) or not source_dir:
            raise ValueError("压缩任务缺少 source_dir")
        if await context.cancelled():
            return {"cancelled": True}

        output_dir = payload.get("output_dir")
        fmt = str(payload.get("format") or settings.compress_format)
        level = int(
            payload["level"] if payload.get("level") is not None else settings.compress_level
        )
        volume_size = payload.get("volume_size")
        if volume_size is None:
            volume_size = settings.compress_volume_size
        overwrite = bool(payload.get("overwrite", False))
        delete_source = bool(
            payload["delete_source"]
            if payload.get("delete_source") is not None
            else settings.compress_delete_source
        )
        upload_cfg = payload.get("upload")
        if upload_cfg is not None and not isinstance(upload_cfg, dict):
            raise ValueError("压缩任务 payload.upload 必须是对象")

        await context.report_progress(0.0, "开始压缩")
        service = get_compress_service()

        def call(
            report: Callable[[ProgressUpdate], None],
            cancel_event: threading.Event,
        ) -> Any:
            def _on_batch_progress(progress: float, message: str | None) -> None:
                report(
                    ProgressUpdate(
                        progress=min(progress, _MAX_RUNNING_PROGRESS),
                        message=message,
                    )
                )

            return service.compress_batch(
                source_dir,
                output_dir=output_dir,
                fmt=fmt,
                level=level,
                volume_size=volume_size,
                password=settings.compress_password,
                overwrite=overwrite,
                delete_source=delete_source,
                defer_delete_source=upload_cfg is not None,
                verify=True,
                on_progress=_on_batch_progress,
                cancel_event=cancel_event,
            )

        try:
            result = await _run_streaming(call, context, label="压缩")
        except SevenZipCancelled:
            return {"cancelled": True}

        if not result.ok:
            summary = "; ".join(
                f"{Path(item.source).name}: {item.error or '未知错误'}" for item in result.failed
            )
            raise RuntimeError(f"部分压缩失败 ({len(result.failed)}/{result.total}): {summary}")

        upload_job_ids: list[str] = []
        if upload_cfg is not None:
            for item in [*result.compressed, *result.skipped]:
                if not item.archives:
                    continue
                upload_payload = _build_derived_upload_payload(
                    archives=item.archives,
                    source=item.source,
                    upload_cfg=upload_cfg,
                    delete_source=delete_source,
                )
                job_info = await context.submit_job(JobKind.UPLOAD.value, upload_payload)
                upload_job_ids.append(job_info.id)

        await context.report_progress(1.0, "压缩完成")
        data = dict(result.model_dump())
        if upload_job_ids:
            data["upload_job_ids"] = upload_job_ids
        return data

    async def catalog_sync(
        payload: dict[str, Any],
        context: JobContext,
    ) -> dict[str, Any]:
        raw_target = payload.get("target") or ""
        if not isinstance(raw_target, str):
            raise ValueError("任务 payload.target 必须是字符串")
        raw_profile = payload.get("profile")
        if raw_profile is not None and not isinstance(raw_profile, str):
            raise ValueError("任务 payload.profile 必须是字符串")
        page_size = int(payload.get("page_size", 500))
        if await context.cancelled():
            return {"cancelled": True}

        await context.report_progress(0.0, "开始同步本地索引")

        async def _progress(files: int, folders: int, path: str) -> None:
            await context.report_progress(
                0.5,
                f"已扫描 {files} 文件 / {folders} 目录：{path}",
            )

        if catalog_service_factory is not None:
            service = catalog_service_factory(raw_profile)
            try:
                result = await service.sync(
                    raw_target,
                    profile=raw_profile,
                    page_size=page_size,
                    on_progress=_progress,
                    cancel_check=context.cancelled,
                )
            except CatalogSyncCancelled:
                return {"cancelled": True}
        else:
            profile_dir = settings.resolve_profile_dir(raw_profile)
            env: dict[str, str] | None = None
            if profile_dir is not None:
                profile_dir.mkdir(parents=True, exist_ok=True)
                env = {"PIKPAK_DIR": str(profile_dir)}
            client = PikPakClient(
                CommandExecutor(executable=settings.pikpak_cli_path, env=env),
                timeout=settings.pikpak_timeout,
            )
            database = Database(settings.database_url)
            await database.init()
            try:
                repo = CatalogRepository(database.session_factory)
                service = CatalogService(repo, client)
                try:
                    result = await service.sync(
                        raw_target,
                        profile=raw_profile,
                        page_size=page_size,
                        on_progress=_progress,
                        cancel_check=context.cancelled,
                    )
                except CatalogSyncCancelled:
                    return {"cancelled": True}
            finally:
                await database.dispose()

        await context.report_progress(1.0, "索引同步完成")
        return asdict(result)

    async def task_import(
        payload: dict[str, Any],
        context: JobContext,
    ) -> dict[str, Any]:
        raw_items = payload.get("items")
        if not isinstance(raw_items, list) or not raw_items:
            raise ValueError("任务 payload.items 必须是非空列表")
        items: list[tuple[str, str | None]] = []
        for entry in raw_items:
            if not isinstance(entry, dict) or not isinstance(entry.get("url"), str):
                raise ValueError("payload.items 每项必须包含字符串 url")
            to = entry.get("to")
            if to is not None and not isinstance(to, str):
                raise ValueError("payload.items[].to 必须是字符串")
            items.append((entry["url"], to))
        raw_profile = payload.get("profile")
        if raw_profile is not None and not isinstance(raw_profile, str):
            raise ValueError("任务 payload.profile 必须是字符串")
        skip_existing = bool(payload.get("skip_existing", True))

        async def _progress(done: int, total: int) -> None:
            await context.report_progress(done / total, f"已提交 {done}/{total}")

        await context.report_progress(0.0, "开始批量导入")
        if library_service_factory is not None:
            service = library_service_factory(raw_profile)
            outcomes = await service.add_many(
                items,
                skip_existing=skip_existing,
                on_progress=_progress,
                cancel_check=context.cancelled,
            )
        else:
            profile_dir = settings.resolve_profile_dir(raw_profile)
            env: dict[str, str] | None = None
            if profile_dir is not None:
                profile_dir.mkdir(parents=True, exist_ok=True)
                env = {"PIKPAK_DIR": str(profile_dir)}
            client = PikPakClient(
                CommandExecutor(executable=settings.pikpak_cli_path, env=env),
                timeout=settings.pikpak_timeout,
            )
            database = Database(settings.database_url)
            await database.init()
            try:
                service = LibraryService(
                    client,
                    CatalogRepository(database.session_factory),
                    profile=raw_profile or "default",
                )
                outcomes = await service.add_many(
                    items,
                    skip_existing=skip_existing,
                    on_progress=_progress,
                    cancel_check=context.cancelled,
                )
            finally:
                await database.dispose()

        if await context.cancelled():
            return {"cancelled": True, "items": [o.to_dict() for o in outcomes]}
        await context.report_progress(1.0, "批量导入完成")
        counts = {
            s: sum(1 for o in outcomes if o.status == s) for s in ("added", "skipped", "failed")
        }
        return {**counts, "items": [o.to_dict() for o in outcomes]}

    return {
        JobKind.TASK_IMPORT.value: task_import,
        JobKind.UPLOAD.value: upload,
        JobKind.DOWNLOAD.value: download,
        JobKind.COMPRESS.value: compress,
        JobKind.CATALOG_SYNC.value: catalog_sync,
    }


def _normalize_upload_paths(raw_path: Any, raw_paths: Any) -> list[Path]:
    if raw_paths is not None:
        if not isinstance(raw_paths, list) or not raw_paths:
            raise ValueError("上传任务 payload.paths 必须是非空列表")
        paths: list[Path] = []
        for item in raw_paths:
            if not isinstance(item, str) or not item:
                raise ValueError("上传任务 payload.paths 元素必须是非空字符串")
            paths.append(Path(item))
        return paths
    if not isinstance(raw_path, str) or not raw_path:
        raise ValueError("上传任务缺少 path")
    return [Path(raw_path)]


def _cleanup_paths_after_upload(cleanup_paths: Any) -> None:
    if not isinstance(cleanup_paths, list):
        return
    for raw in cleanup_paths:
        if isinstance(raw, str) and raw:
            delete_local_path(Path(raw))


def _build_derived_upload_payload(
    *,
    archives: list[str],
    source: str,
    upload_cfg: dict[str, Any],
    delete_source: bool,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "parent_id": str(upload_cfg.get("parent_id") or ""),
        "parallel": int(upload_cfg.get("parallel", 3)),
        "part_size": upload_cfg.get("part_size"),
    }
    if len(archives) == 1:
        payload["path"] = archives[0]
    else:
        payload["paths"] = archives
    if upload_cfg.get("profile") is not None:
        payload["profile"] = upload_cfg["profile"]
    if delete_source:
        payload["cleanup_paths"] = [source]
    return payload


async def _run_streaming[T](
    call: Callable[[Callable[[ProgressUpdate], None], threading.Event], T],
    context: JobContext,
    *,
    label: str,
) -> T:
    """在线程中执行流式任务, 把进度与取消信号接到任务上下文."""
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
            msg = update.message or f"{label}中 {update.progress:.0%}"
            if label in ("上传", "下载"):
                msg = f"{label}中 {update.progress:.0%}"
            await context.report_progress(update.progress, msg)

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
