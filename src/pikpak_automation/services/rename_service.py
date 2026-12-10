"""基于平台唯一 ID 与上传时间戳的自动重命名与存量目录整理服务."""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from ..adapters.pikpak.client import PikPakClient
from ..adapters.pikpak.models import PikPakFile
from ..adapters.ytdlp import (
    YtDlpClient,
    YtDlpEntry,
    YtDlpVideoDetail,
    extract_standard_video_id,
    format_video_stem,
    normalize_title_for_match,
)
from ..storage.catalog_repository import CatalogRepository, normalize_source_url
from ..storage.models import Video
from ..storage.rename_repository import RenameRepository
from ..storage.source_repository import SourceRepository
from .cloud_task_service import CloudTaskService
from .file_service import FileService

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class ReconcileOutcome:
    """单条待重命名任务的处理结果."""

    task_id: str
    video_id: str
    status: str  # done / pending / conflict / failed
    file_id: str | None = None
    old_name: str | None = None
    new_name: str | None = None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class OrganizeItem:
    """存量目录整理中的单条文件处理记录."""

    file_id: str
    old_name: str
    status: str  # renamed / planned / skipped_standard / conflict / unmatched / failed
    video_id: str | None = None
    new_name: str | None = None
    source_url: str | None = None
    reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class OrganizeResult:
    """存量目录整理汇总结果."""

    folder: str
    dry_run: bool = False
    total_files: int = 0
    items: list[OrganizeItem] = field(default_factory=list)
    conflicts: dict[str, list[str]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "folder": self.folder,
            "dry_run": self.dry_run,
            "total_files": self.total_files,
            "items": [item.to_dict() for item in self.items],
            "conflicts": self.conflicts,
            "summary": {
                "renamed": sum(i.status == "renamed" for i in self.items),
                "planned": sum(i.status == "planned" for i in self.items),
                "skipped_standard": sum(i.status == "skipped_standard" for i in self.items),
                "conflict": sum(i.status == "conflict" for i in self.items),
                "unmatched": sum(i.status == "unmatched" for i in self.items),
                "failed": sum(i.status == "failed" for i in self.items),
            },
        }


@dataclass(frozen=True, slots=True)
class _VideoMeta:
    platform: str
    video_id: str
    title: str
    webpage_url: str
    upload_date: str | None = None
    upload_timestamp: int | None = None


def _meta_from_video(video: Video) -> _VideoMeta:
    extra = video.extra_data or {}
    raw_ts = extra.get("upload_timestamp")
    ts = int(raw_ts) if isinstance(raw_ts, int) and raw_ts > 0 else None
    return _VideoMeta(
        platform=video.platform,
        video_id=video.video_id,
        title=video.title,
        webpage_url=video.webpage_url,
        upload_date=video.upload_date,
        upload_timestamp=ts,
    )


def _meta_from_detail(detail: YtDlpVideoDetail) -> _VideoMeta:
    return _VideoMeta(
        platform=detail.platform,
        video_id=detail.video_id,
        title=detail.title,
        webpage_url=detail.webpage_url,
        upload_date=detail.upload_date,
        upload_timestamp=detail.upload_timestamp,
    )


def _extract_params_url(file_obj: PikPakFile) -> str | None:
    raw = file_obj.model_dump()
    params = raw.get("params")
    if isinstance(params, dict):
        url = params.get("url")
        if isinstance(url, str) and url.strip():
            return url.strip()
    return None


class RenameService:
    """封装离线任务完成后的自动重命名与存量目录去重整理."""

    def __init__(
        self,
        client: PikPakClient,
        *,
        rename_repo: RenameRepository | None = None,
        catalog_repo: CatalogRepository | None = None,
        source_repo: SourceRepository | None = None,
        ytdlp_client: YtDlpClient | None = None,
        profile: str = "default",
    ) -> None:
        self._client = client
        self._files = FileService(client)
        self._tasks = CloudTaskService(client)
        self._rename_repo = rename_repo
        self._catalog_repo = catalog_repo
        self._source_repo = source_repo
        self._ytdlp = ytdlp_client
        self._profile = profile

    async def reconcile_pending(
        self,
        *,
        task_ids: set[str] | None = None,
        limit: int = 100,
    ) -> list[ReconcileOutcome]:
        """检查待重命名记录, 对已完成的离线任务执行 PikPak rename."""
        if self._rename_repo is None:
            raise ValueError("reconcile_pending 需要 RenameRepository")
        rows = await self._rename_repo.list_pending(profile=self._profile, limit=limit)
        if task_ids is not None:
            rows = [row for row in rows if row.task_id in task_ids]

        outcomes: list[ReconcileOutcome] = []
        for row in rows:
            outcome = await self._reconcile_one(row.task_id, row.video_id, row.target_stem)
            outcomes.append(outcome)
        return outcomes

    async def wait_and_reconcile(
        self,
        task_ids: set[str],
        *,
        poll_interval: float = 3.0,
        timeout: float = 60.0,
        cancel_check: Callable[[], Awaitable[bool]] | None = None,
    ) -> list[ReconcileOutcome]:
        """在限定时间内轮询等待指定 task_ids 完成并重命名, 未完成的保留为 pending."""
        if not task_ids:
            return []
        remaining = set(task_ids)
        latest: dict[str, ReconcileOutcome] = {}
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.0, timeout)

        while remaining:
            if cancel_check is not None and await cancel_check():
                break
            batch = await self.reconcile_pending(task_ids=remaining)
            for item in batch:
                latest[item.task_id] = item
                if item.status != "pending":
                    remaining.discard(item.task_id)
            if not remaining or loop.time() >= deadline:
                break
            await asyncio.sleep(min(poll_interval, max(0.1, deadline - loop.time())))

        return list(latest.values())

    async def _reconcile_one(
        self,
        task_id: str,
        video_id: str,
        target_stem: str,
    ) -> ReconcileOutcome:
        assert self._rename_repo is not None
        try:
            task = await asyncio.to_thread(self._tasks.get, task_id)
        except Exception as exc:
            logger.warning("查询离线任务状态失败 (%s): %s", task_id, exc)
            return ReconcileOutcome(
                task_id=task_id,
                video_id=video_id,
                status="pending",
                error=str(exc),
            )

        status_lower = (task.status or "").strip().lower()
        if status_lower in {"error", "failed", "deleted"}:
            err = task.message or f"离线任务状态异常: {task.status}"
            await self._rename_repo.mark_status(task_id, "failed", error=err)
            return ReconcileOutcome(
                task_id=task_id,
                video_id=video_id,
                status="failed",
                error=err,
            )

        if status_lower != "complete":
            return ReconcileOutcome(
                task_id=task_id,
                video_id=video_id,
                status="pending",
            )

        file_id = (task.file_id or "").strip()
        if not file_id:
            err = "离线任务已完成但未返回 file_id"
            await self._rename_repo.mark_status(task_id, "failed", error=err)
            return ReconcileOutcome(
                task_id=task_id,
                video_id=video_id,
                status="failed",
                error=err,
            )

        old_name = (task.file_name or "").strip()
        parent_id = ""
        if not old_name or not Path(old_name).suffix:
            try:
                file_obj = await asyncio.to_thread(self._files.get_file, file_id)
                old_name = file_obj.name or old_name
                parent_id = file_obj.parent_id or ""
            except Exception as exc:
                logger.debug("获取文件详情失败 (%s): %s", file_id, exc)

        ext = Path(old_name).suffix if old_name else ""
        new_name = f"{target_stem}{ext}"

        if old_name == new_name:
            await self._rename_repo.mark_status(
                task_id,
                "done",
                file_id=file_id,
                new_name=new_name,
            )
            return ReconcileOutcome(
                task_id=task_id,
                video_id=video_id,
                status="done",
                file_id=file_id,
                old_name=old_name,
                new_name=new_name,
            )

        if await self._has_conflict(
            file_id=file_id, video_id=video_id, new_name=new_name, parent_id=parent_id
        ):
            err = f"目标目录已存在同 ID 或同名文件: {new_name}"
            await self._rename_repo.mark_status(
                task_id,
                "conflict",
                file_id=file_id,
                new_name=new_name,
                error=err,
            )
            return ReconcileOutcome(
                task_id=task_id,
                video_id=video_id,
                status="conflict",
                file_id=file_id,
                old_name=old_name,
                new_name=new_name,
                error=err,
            )

        try:
            await asyncio.to_thread(self._client.rename, file_id, new_name)
        except Exception as exc:
            err = f"重命名失败: {exc}"
            await self._rename_repo.mark_status(
                task_id,
                "failed",
                file_id=file_id,
                new_name=new_name,
                error=err,
            )
            return ReconcileOutcome(
                task_id=task_id,
                video_id=video_id,
                status="failed",
                file_id=file_id,
                old_name=old_name,
                new_name=new_name,
                error=err,
            )

        if self._catalog_repo is not None:
            await self._catalog_repo.update_file_name(file_id, new_name, profile=self._profile)

        await self._rename_repo.mark_status(
            task_id,
            "done",
            file_id=file_id,
            new_name=new_name,
        )
        return ReconcileOutcome(
            task_id=task_id,
            video_id=video_id,
            status="done",
            file_id=file_id,
            old_name=old_name,
            new_name=new_name,
        )

    async def _has_conflict(
        self,
        *,
        file_id: str,
        video_id: str,
        new_name: str,
        parent_id: str,
    ) -> bool:
        if self._catalog_repo is not None:
            existing = await self._catalog_repo.find_by_video_id(video_id, profile=self._profile)
            if any(rec.id != file_id for rec in existing):
                return True
        if parent_id:
            try:
                siblings = await asyncio.to_thread(
                    lambda: list(self._files.iter_files(parent_id, kind="file"))
                )
                for sib in siblings:
                    if sib.id == file_id:
                        continue
                    if sib.name == new_name or extract_standard_video_id(sib.name) == video_id:
                        return True
            except Exception as exc:
                logger.debug("检查同级目录冲突失败 (%s): %s", parent_id, exc)
        return False

    async def organize_folder(
        self,
        folder_path: str,
        *,
        creator_url: str | None = None,
        ytdlp_args: tuple[str, ...] = (),
        dry_run: bool = False,
        fetch_missing_details: bool = True,
    ) -> OrganizeResult:
        """整理云盘存量目录: 按 source_url 优先 + 标题归一化精确匹配规范化命名并检测重复."""
        folder_id = await asyncio.to_thread(self._files.resolve_path, folder_path, kind="folder")
        files = await asyncio.to_thread(
            lambda: list(self._files.iter_files(folder_id, kind="file"))
        )
        result = OrganizeResult(folder=folder_path, dry_run=dry_run, total_files=len(files))
        if not files:
            return result

        # 1. 构建已知视频元数据索引 (来自本地 videos 表 + 可选 yt-dlp 列表)
        url_index: dict[str, _VideoMeta] = {}
        title_index: dict[str, list[_VideoMeta]] = defaultdict(list)
        entry_url_index: dict[str, YtDlpEntry] = {}
        entry_title_index: dict[str, list[YtDlpEntry]] = defaultdict(list)

        if creator_url and self._ytdlp is not None:
            try:
                entries = await self._ytdlp.afetch_playlist(
                    creator_url,
                    extra_args=ytdlp_args,
                )
                for entry in entries:
                    norm_u = normalize_source_url(entry.webpage_url)
                    entry_url_index[norm_u] = entry
                    norm_t = normalize_title_for_match(entry.title)
                    if norm_t:
                        entry_title_index[norm_t].append(entry)
            except Exception as exc:
                logger.warning("抓取创作者列表用于标题反查失败 (%s): %s", creator_url, exc)

        if self._source_repo is not None and entry_url_index:
            keys = [(e.platform, e.video_id) for e in entry_url_index.values() if e.video_id]
            known_videos = await self._source_repo.get_videos_map(keys)
            for video in known_videos.values():
                video_meta = _meta_from_video(video)
                url_index[normalize_source_url(video_meta.webpage_url)] = video_meta
                norm_t = normalize_title_for_match(video_meta.title)
                if norm_t:
                    title_index[norm_t].append(video_meta)

        # 2. 分离已规范化文件与待整理候选文件
        existing_standard: dict[str, list[PikPakFile]] = defaultdict(list)
        candidates: list[PikPakFile] = []

        for file_obj in files:
            std_vid = extract_standard_video_id(file_obj.name)
            if std_vid is not None:
                existing_standard[std_vid].append(file_obj)
                result.items.append(
                    OrganizeItem(
                        file_id=file_obj.id,
                        old_name=file_obj.name,
                        status="skipped_standard",
                        video_id=std_vid,
                    )
                )
            else:
                candidates.append(file_obj)

        # 3. 为候选文件匹配 video_id 与元数据
        matched_groups: dict[str, list[tuple[PikPakFile, _VideoMeta, str | None]]] = defaultdict(
            list
        )

        for file_obj in candidates:
            src_url = await self._resolve_file_source_url(file_obj)
            meta: _VideoMeta | None = None

            if src_url:
                norm_u = normalize_source_url(src_url)
                meta = url_index.get(norm_u)
                if meta is None and fetch_missing_details and self._ytdlp is not None:
                    meta = await self._fetch_detail_meta(src_url, ytdlp_args)
                    if meta is not None:
                        url_index[norm_u] = meta
                if meta is None and norm_u in entry_url_index:
                    entry = entry_url_index[norm_u]
                    meta = _VideoMeta(
                        platform=entry.platform,
                        video_id=entry.video_id,
                        title=entry.title,
                        webpage_url=entry.webpage_url,
                    )

            if meta is None and not src_url:
                norm_stem = normalize_title_for_match(Path(file_obj.name).stem)
                if norm_stem:
                    db_hits = title_index.get(norm_stem, [])
                    if len(db_hits) == 1:
                        meta = db_hits[0]
                    elif not db_hits:
                        entry_hits = entry_title_index.get(norm_stem, [])
                        if len(entry_hits) == 1:
                            entry = entry_hits[0]
                            if fetch_missing_details and self._ytdlp is not None:
                                meta = await self._fetch_detail_meta(entry.webpage_url, ytdlp_args)
                            if meta is None:
                                meta = _VideoMeta(
                                    platform=entry.platform,
                                    video_id=entry.video_id,
                                    title=entry.title,
                                    webpage_url=entry.webpage_url,
                                )

            if meta is None or not meta.video_id:
                result.items.append(
                    OrganizeItem(
                        file_id=file_obj.id,
                        old_name=file_obj.name,
                        status="unmatched",
                        source_url=src_url,
                        reason="无法通过 source_url 或标题唯一匹配视频 ID",
                    )
                )
                continue

            matched_groups[meta.video_id].append((file_obj, meta, src_url))

        # 4. 检测冲突并执行重命名 (或 dry-run 预览)
        for video_id, group in matched_groups.items():
            already = existing_standard.get(video_id, [])
            if already or len(group) > 1:
                conflict_names = [f.name for f in already] + [f.name for f, _, _ in group]
                result.conflicts[video_id] = conflict_names
                for file_obj, _, src_url in group:
                    result.items.append(
                        OrganizeItem(
                            file_id=file_obj.id,
                            old_name=file_obj.name,
                            status="conflict",
                            video_id=video_id,
                            source_url=src_url,
                            reason=f"检测到同 ID 重复文件 ({len(conflict_names)} 份)",
                        )
                    )
                continue

            file_obj, meta, src_url = group[0]
            ext = Path(file_obj.name).suffix
            stem = format_video_stem(
                video_id=meta.video_id,
                upload_timestamp=meta.upload_timestamp,
                upload_date=meta.upload_date,
            )
            new_name = f"{stem}{ext}"

            if dry_run:
                result.items.append(
                    OrganizeItem(
                        file_id=file_obj.id,
                        old_name=file_obj.name,
                        status="planned",
                        video_id=video_id,
                        new_name=new_name,
                        source_url=src_url or meta.webpage_url,
                    )
                )
                continue

            try:
                await asyncio.to_thread(self._client.rename, file_obj.id, new_name)
                if self._catalog_repo is not None:
                    await self._catalog_repo.update_file_name(
                        file_obj.id,
                        new_name,
                        profile=self._profile,
                    )
                result.items.append(
                    OrganizeItem(
                        file_id=file_obj.id,
                        old_name=file_obj.name,
                        status="renamed",
                        video_id=video_id,
                        new_name=new_name,
                        source_url=src_url or meta.webpage_url,
                    )
                )
            except Exception as exc:
                result.items.append(
                    OrganizeItem(
                        file_id=file_obj.id,
                        old_name=file_obj.name,
                        status="failed",
                        video_id=video_id,
                        new_name=new_name,
                        source_url=src_url or meta.webpage_url,
                        reason=str(exc),
                    )
                )

        return result

    async def _resolve_file_source_url(self, file_obj: PikPakFile) -> str | None:
        if self._catalog_repo is not None:
            rec = await self._catalog_repo.get_file(file_obj.id, profile=self._profile)
            if rec is not None and rec.source_url:
                return rec.source_url
        url = _extract_params_url(file_obj)
        if url:
            return url
        try:
            detailed = await asyncio.to_thread(self._files.get_file, file_obj.id)
            return _extract_params_url(detailed)
        except Exception as exc:
            logger.debug("读取文件来源元数据失败 (%s): %s", file_obj.id, exc)
            return None

    async def _fetch_detail_meta(
        self,
        url: str,
        ytdlp_args: tuple[str, ...],
    ) -> _VideoMeta | None:
        assert self._ytdlp is not None
        try:
            detail = await self._ytdlp.afetch_video_detail(url, extra_args=ytdlp_args)
        except Exception as exc:
            logger.debug("抓取视频详情失败 (%s): %s", url, exc)
            return None
        if detail is None:
            return None
        if self._source_repo is not None:
            try:
                await self._source_repo.record_video_snapshot(detail)
            except Exception as exc:
                logger.debug("写入视频详情快照失败 (%s): %s", url, exc)
        return _meta_from_detail(detail)
