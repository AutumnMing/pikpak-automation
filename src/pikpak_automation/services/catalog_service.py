"""云端文件本地索引采集与查询服务."""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict, deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from ..adapters.pikpak.client import PikPakAuthenticationError, PikPakClient, PikPakError
from ..adapters.pikpak.models import FilePage, PikPakFile
from ..storage.catalog_repository import (
    CatalogEntry,
    CatalogRecord,
    CatalogRepository,
    CatalogStats,
    CatalogTreeRow,
    FolderStat,
)
from ..storage.models import utcnow
from .file_service import FileService, parse_size_bytes

logger = logging.getLogger(__name__)

CatalogProgressCallback = Callable[[int, int, str], Awaitable[None] | None]
CatalogCancelCheck = Callable[[], Awaitable[bool]]


class CatalogSyncCancelled(RuntimeError):
    """云端索引同步被取消."""


@dataclass(frozen=True, slots=True)
class CatalogSyncResult:
    """云端索引同步结果."""

    run_id: str
    profile: str
    root_path: str
    scanned_files: int
    scanned_folders: int
    marked_trashed: int


class CatalogTreeNode(BaseModel):
    """本地索引库组装的轻量嵌套树节点."""

    id: str
    parent_id: str
    path: str
    name: str
    kind: str
    size_bytes: int
    children: list[CatalogTreeNode] = Field(default_factory=list)


@dataclass(slots=True)
class CleanupReport:
    """清理候选报告(只读); removable_records 汇总所有建议移入回收站的条目."""

    low_res: list[CatalogRecord] = field(default_factory=list)
    short: list[CatalogRecord] = field(default_factory=list)
    empty_folders: list[CatalogRecord] = field(default_factory=list)
    # 每组: (保留的一份, 建议删除的其余副本)
    duplicates: list[tuple[CatalogRecord, list[CatalogRecord]]] = field(default_factory=list)

    @property
    def duplicate_removals(self) -> list[CatalogRecord]:
        return [item for _, extras in self.duplicates for item in extras]

    def removable_records(self) -> list[CatalogRecord]:
        seen: set[str] = set()
        result: list[CatalogRecord] = []
        for item in [*self.low_res, *self.short, *self.duplicate_removals, *self.empty_folders]:
            if item.id not in seen:
                seen.add(item.id)
                result.append(item)
        return result


class CatalogService:
    """封装云端目录全量/局部元数据采集与本地索引查询."""

    def __init__(
        self,
        repository: CatalogRepository,
        client: PikPakClient | None = None,
    ) -> None:
        self._repo = repository
        self._client = client

    async def sync(
        self,
        target: str = "",
        *,
        profile: str | None = None,
        page_size: int = 500,
        delay_seconds: float = 0.0,
        max_retries: int = 3,
        backoff_base: float = 2.0,
        resume: bool = False,
        on_progress: CatalogProgressCallback | None = None,
        cancel_check: CatalogCancelCheck | None = None,
    ) -> CatalogSyncResult:
        """通过 ls --raw 遍历云端目录树并幂等写入本地数据库."""
        if self._client is None:
            raise RuntimeError("CatalogService 未配置 PikPakClient，无法执行云端同步")

        effective_profile = profile or "default"
        root_id, root_path, can_prune = await asyncio.to_thread(
            self._resolve_sync_root,
            self._client,
            target,
        )
        run = await self._repo.create_sync_run(
            profile=effective_profile,
            root_path=root_path,
        )
        seen_before = run.started_at
        if seen_before.tzinfo is None:
            seen_before = seen_before.replace(tzinfo=UTC)

        skip_folder_ids: set[str] = set()
        if resume:
            failed_run = await self._repo.get_last_failed_sync_run(
                profile=effective_profile,
                root_path=root_path,
            )
            if failed_run is not None:
                failed_start = failed_run.started_at
                if failed_start.tzinfo is None:
                    failed_start = failed_start.replace(tzinfo=UTC)
                seen_before = failed_start
                skip_folder_ids = await self._repo.list_recent_folder_ids(
                    profile=effective_profile,
                    since=failed_start,
                )
        scanned_files = 0
        scanned_folders = 0

        try:
            queue: deque[tuple[str, str]] = deque([(root_id, root_path)])
            while queue:
                if cancel_check is not None and await cancel_check():
                    raise CatalogSyncCancelled("索引同步已取消")

                folder_id, folder_path = queue.popleft()
                if folder_id and folder_id in skip_folder_ids:
                    continue
                token: str | None = None
                while True:
                    if cancel_check is not None and await cancel_check():
                        raise CatalogSyncCancelled("索引同步已取消")

                    page = await self._list_page_with_retry(
                        folder_id,
                        page_size=page_size,
                        token=token,
                        max_retries=max_retries,
                        backoff_base=backoff_base,
                    )
                    if page.files:
                        now = utcnow()
                        stamp = now if now >= seen_before else seen_before
                        entries: list[CatalogEntry] = []
                        for item in page.files:
                            entry = _to_catalog_entry(
                                item,
                                profile=effective_profile,
                                parent_id=folder_id,
                                parent_path=folder_path,
                                seen_at=stamp,
                            )
                            entries.append(entry)
                            if entry.kind == "folder":
                                scanned_folders += 1
                                queue.append((entry.id, entry.path))
                            else:
                                scanned_files += 1
                        await self._repo.upsert_files(entries)

                    if on_progress is not None:
                        maybe_coro = on_progress(scanned_files, scanned_folders, folder_path)
                        if maybe_coro is not None:
                            await maybe_coro

                    if not page.next_page_token:
                        break
                    token = page.next_page_token
                    if delay_seconds > 0:
                        await asyncio.sleep(delay_seconds)

                if delay_seconds > 0 and queue:
                    await asyncio.sleep(delay_seconds)

            marked_trashed = 0
            if can_prune:
                marked_trashed = await self._repo.mark_missing_trashed(
                    profile=effective_profile,
                    root_path=root_path,
                    seen_before=seen_before,
                )

            await self._repo.finish_sync_run(
                run.id,
                status="succeeded",
                scanned_files=scanned_files,
                scanned_folders=scanned_folders,
                marked_trashed=marked_trashed,
            )
            return CatalogSyncResult(
                run_id=run.id,
                profile=effective_profile,
                root_path=root_path,
                scanned_files=scanned_files,
                scanned_folders=scanned_folders,
                marked_trashed=marked_trashed,
            )
        except Exception as exc:
            await self._repo.finish_sync_run(
                run.id,
                status="failed",
                scanned_files=scanned_files,
                scanned_folders=scanned_folders,
                marked_trashed=0,
                error=str(exc),
            )
            raise

    async def search(
        self,
        query: str,
        *,
        profile: str | None = None,
        kind: Literal["file", "folder"] | None = None,
        source_type: str | None = None,
        under: str | None = None,
        min_size_bytes: int | None = None,
        max_size_bytes: int | None = None,
        min_duration: int | None = None,
        min_height: int | None = None,
        include_trashed: bool = False,
        limit: int = 50,
    ) -> list[CatalogRecord]:
        """在本地索引库中按关键字模糊检索."""
        return await self._repo.search(
            query,
            profile=profile or "default",
            kind=kind,
            source_type=source_type,
            under=under,
            min_size_bytes=min_size_bytes,
            max_size_bytes=max_size_bytes,
            min_duration=min_duration,
            min_height=min_height,
            include_trashed=include_trashed,
            limit=limit,
        )

    async def check_url(
        self,
        url: str,
        *,
        profile: str | None = None,
        include_trashed: bool = False,
    ) -> list[CatalogRecord]:
        """检查指定来源链接是否已保存在本地索引库中."""
        return await self._repo.find_by_source_url(
            url,
            profile=profile or "default",
            include_trashed=include_trashed,
        )

    async def find_duplicates(
        self,
        *,
        by: Literal["hash", "source_url"] = "hash",
        profile: str | None = None,
        under: str | None = None,
    ) -> dict[str, list[CatalogRecord]]:
        """查找本地索引库中存在重复的文件组(可限定目录范围)."""
        return await self._repo.find_duplicates(
            by=by,
            profile=profile or "default",
            under=under,
        )

    async def cleanup_report(
        self,
        *,
        under: str | None = None,
        min_height: int | None = None,
        min_duration: int | None = None,
        empty_folders: bool = False,
        dupes: bool = False,
        profile: str | None = None,
    ) -> CleanupReport:
        """生成清理候选报告(不修改任何数据). 至少需要启用一项条件."""
        if min_height is None and min_duration is None and not empty_folders and not dupes:
            raise ValueError(
                "至少指定一项清理条件: min_height / min_duration / empty_folders / dupes"
            )
        effective = profile or "default"
        report = CleanupReport()
        if min_height is not None:
            report.low_res = await self._repo.query_files(
                profile=effective, under=under, max_height=min_height
            )
        if min_duration is not None:
            report.short = await self._repo.query_files(
                profile=effective, under=under, max_duration=min_duration
            )
        if empty_folders:
            report.empty_folders = await self._repo.list_empty_folders(
                profile=effective, under=under
            )
        if dupes:
            groups = await self._repo.find_duplicates(by="hash", profile=effective, under=under)
            far_future = datetime.max.replace(tzinfo=UTC)

            def keep_key(item: CatalogRecord) -> tuple[datetime, str]:
                created = item.cloud_created_at
                if created is not None and created.tzinfo is None:
                    created = created.replace(tzinfo=UTC)
                return (created or far_future, item.path)

            for items in groups.values():
                ordered = sorted(items, key=keep_key)
                report.duplicates.append((ordered[0], ordered[1:]))
        return report

    async def folder_stats(
        self,
        root: str = "/",
        *,
        depth: int = 1,
        sort: Literal["size", "count", "name", "recent"] = "size",
        top: int | None = None,
        include_trashed: bool = False,
        profile: str | None = None,
    ) -> list[FolderStat]:
        """按目录(作者/模特等)汇总文件数与大小并排序."""
        items = await self._repo.folder_stats(
            profile=profile or "default",
            root_path=root,
            depth=depth,
            include_trashed=include_trashed,
        )
        epoch = datetime.min.replace(tzinfo=UTC)
        keys = {
            "size": (lambda x: x.total_bytes, True),
            "count": (lambda x: x.files, True),
            "name": (lambda x: x.name.lower(), False),
            "recent": (lambda x: x.last_modified or epoch, True),
        }
        key, reverse = keys[sort]
        try:
            items.sort(key=key, reverse=reverse)
        except TypeError:  # 时区混用兜底
            items.sort(key=lambda x: x.total_bytes, reverse=True)
        return items[:top] if top else items

    async def get_stats(self, *, profile: str | None = None) -> CatalogStats:
        """获取本地索引库统计概况."""
        return await self._repo.get_stats(profile=profile or "default")

    async def get_entry(self, target: str, *, profile: str | None = None) -> CatalogRecord | None:
        """按 ID 或 /路径 从本地索引库查询单条记录."""
        effective_profile = profile or "default"
        stripped = target.strip()
        if not stripped:
            raise ValueError("目标 ID 或路径不能为空")
        if stripped.startswith("/"):
            return await self._repo.get_by_path(stripped, profile=effective_profile)
        return await self._repo.get_file(stripped, profile=effective_profile)

    async def tree(
        self,
        target: str = "",
        *,
        profile: str | None = None,
        max_depth: int | None = None,
        include_trashed: bool = False,
    ) -> list[CatalogTreeNode]:
        """从本地索引库组装嵌套树形结构（跳过 raw_data，支持指定目录与最大深度）."""
        if max_depth is not None and max_depth < 0:
            raise ValueError("max_depth 不能小于 0")
        effective_profile = profile or "default"
        stripped = target.strip()
        if not stripped or stripped == "/":
            rows = await self._repo.list_tree_rows(
                profile=effective_profile,
                root_path="/",
                include_trashed=include_trashed,
            )
            root_id: str | None = ""
        else:
            entry = await self.get_entry(stripped, profile=effective_profile)
            if entry is not None:
                if entry.kind != "folder":
                    raise ValueError(f"目标不是文件夹：{target}")
                root_id = entry.id
                rows = await self._repo.list_tree_rows(
                    profile=effective_profile,
                    root_path=entry.path,
                    include_trashed=include_trashed,
                )
            elif stripped.startswith("/"):
                normalized_root = "/" + stripped.strip("/")
                rows = await self._repo.list_tree_rows(
                    profile=effective_profile,
                    root_path=normalized_root,
                    include_trashed=include_trashed,
                )
                if not rows:
                    raise ValueError(f"本地索引库中未找到目录：{target}")
                root_id = None
            else:
                raise ValueError(f"本地索引库中未找到目录：{target}")

        known_ids = {row.id for row in rows}
        by_parent: dict[str, list[CatalogTreeRow]] = defaultdict(list)
        top_rows: list[CatalogTreeRow] = []
        for row in rows:
            by_parent[row.parent_id].append(row)
            if root_id is None and row.parent_id not in known_ids:
                top_rows.append(row)

        def _build_from_rows(level_rows: list[CatalogTreeRow], depth: int) -> list[CatalogTreeNode]:
            nodes: list[CatalogTreeNode] = []
            for row in level_rows:
                children: list[CatalogTreeNode] = []
                if row.kind == "folder" and (max_depth is None or depth < max_depth):
                    children = _build_from_rows(by_parent.get(row.id, []), depth + 1)
                nodes.append(
                    CatalogTreeNode(
                        id=row.id,
                        parent_id=row.parent_id,
                        path=row.path,
                        name=row.name,
                        kind=row.kind,
                        size_bytes=row.size_bytes,
                        children=children,
                    )
                )
            return nodes

        initial_rows = top_rows if root_id is None else by_parent.get(root_id, [])
        return _build_from_rows(initial_rows, 0)

    @staticmethod
    def _resolve_sync_root(client: PikPakClient, target: str) -> tuple[str, str, bool]:
        stripped = target.strip()
        if not stripped or stripped == "/":
            return "", "/", True
        if stripped.startswith("/"):
            normalized = "/" + stripped.strip("/")
            resolved_id = FileService(client).resolve_path(normalized, kind="folder")
            return resolved_id, normalized, True
        info = client.get_file(stripped)
        return info.id, f"/{info.name}", False

    async def _list_page_with_retry(
        self,
        folder_id: str,
        *,
        page_size: int,
        token: str | None,
        max_retries: int,
        backoff_base: float,
    ) -> FilePage:
        assert self._client is not None
        attempts = max(0, max_retries)
        for attempt in range(attempts + 1):
            try:
                return await asyncio.to_thread(
                    self._client.list_files,
                    folder_id,
                    limit=page_size,
                    token=token,
                    raw=True,
                )
            except PikPakAuthenticationError:
                raise
            except PikPakError as exc:
                if attempt >= attempts:
                    raise
                wait_seconds = backoff_base * (2**attempt)
                logger.warning(
                    "ls --raw 遇到错误 (%s), 第 %d/%d 次重试前等待 %.2fs",
                    exc,
                    attempt + 1,
                    attempts,
                    wait_seconds,
                )
                if wait_seconds > 0:
                    await asyncio.sleep(wait_seconds)
        raise RuntimeError("unreachable")


def _to_catalog_entry(
    item: PikPakFile,
    *,
    profile: str,
    parent_id: str,
    parent_path: str,
    seen_at: datetime,
) -> CatalogEntry:
    raw = item.model_dump(mode="json")
    kind = _normalize_kind(item.kind)
    full_path = f"{parent_path.rstrip('/')}/{item.name}"
    if not full_path.startswith("/"):
        full_path = f"/{full_path}"

    params = raw.get("params")
    source_platform: str | None = None
    source_url: str | None = None
    original_share_id: str | None = None
    source_task_id: str | None = None
    duration_sec: int | None = None
    width: int | None = None
    height: int | None = None
    if isinstance(params, dict):
        source_platform = _non_empty_str(params.get("platform"))
        source_url = _non_empty_str(params.get("url"))
        original_share_id = _non_empty_str(params.get("original_share_id"))
        source_task_id = _non_empty_str(params.get("task_id"))
        duration_sec = _parse_int(params.get("duration"))
        width = _parse_int(params.get("width"))
        height = _parse_int(params.get("height"))

    source_type = _classify_source(
        source_platform=source_platform,
        source_url=source_url,
        original_share_id=original_share_id,
    )
    size_bytes = 0 if kind == "folder" else _parse_size_bytes(item.size)
    created_raw = raw.get("created_time") or item.created
    modified_raw = raw.get("modified_time") or item.modified

    return CatalogEntry(
        id=item.id,
        parent_id=item.parent_id if item.parent_id is not None else parent_id,
        path=full_path,
        name=item.name,
        kind=kind,
        profile=profile,
        size_bytes=size_bytes,
        mime_type=item.mime_type,
        hash=_non_empty_str(item.hash),
        source_type=source_type,
        source_platform=source_platform,
        source_url=source_url,
        original_share_id=original_share_id,
        source_task_id=source_task_id,
        duration_sec=duration_sec,
        width=width,
        height=height,
        starred=bool(raw.get("starred", False)),
        trashed=bool(raw.get("trashed", False)),
        cloud_created_at=_parse_datetime(created_raw),
        cloud_modified_at=_parse_datetime(modified_raw),
        raw_data=raw,
        last_seen_at=seen_at,
    )


def _classify_source(
    *,
    source_platform: str | None,
    source_url: str | None,
    original_share_id: str | None,
) -> str:
    if source_url and source_url.lower().startswith("magnet:"):
        return "magnet"
    if source_platform == "Share" or original_share_id:
        return "share"
    if source_url:
        return "url"
    return "upload"


def _normalize_kind(kind: str | None) -> str:
    if kind in ("folder", "drive#folder"):
        return "folder"
    return "file"


def _parse_size_bytes(size: str | int | None) -> int:
    if isinstance(size, int):
        return max(0, size)
    if not size:
        return 0
    stripped = str(size).strip()
    if stripped.isdigit():
        return int(stripped)
    return parse_size_bytes(stripped)


def _parse_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(float(str(value).strip()))
    except ValueError:
        return None


def _non_empty_str(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def _parse_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt
