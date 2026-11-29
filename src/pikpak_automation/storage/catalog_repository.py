"""云端文件本地索引仓储."""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import CursorResult, func, or_, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from .models import CloudFile, SyncRun, utcnow

_UPSERT_BATCH_SIZE = 100


@dataclass(frozen=True, slots=True)
class CatalogEntry:
    """待写入本地索引库的单条文件/目录数据."""

    id: str
    parent_id: str
    path: str
    name: str
    kind: str
    profile: str = "default"
    size_bytes: int = 0
    mime_type: str | None = None
    hash: str | None = None
    source_url: str | None = None
    source_task_id: str | None = None
    duration_sec: int | None = None
    width: int | None = None
    height: int | None = None
    starred: bool = False
    trashed: bool = False
    cloud_created_at: datetime | None = None
    cloud_modified_at: datetime | None = None
    raw_data: dict[str, Any] = field(default_factory=dict)
    last_seen_at: datetime = field(default_factory=utcnow)


@dataclass(frozen=True, slots=True)
class CatalogStats:
    """本地索引库统计汇总."""

    profile: str
    files: int
    folders: int
    trashed: int
    total_bytes: int
    last_sync: SyncRun | None = None


@dataclass(frozen=True, slots=True)
class CatalogTreeRow:
    """用于组装本地目录树的轻量投影行（不含 raw_data）."""

    id: str
    parent_id: str
    path: str
    name: str
    kind: str
    size_bytes: int


class CatalogRepository:
    """封装云端文件本地索引的批量 Upsert 与查询."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def upsert_files(self, entries: Sequence[CatalogEntry]) -> int:
        """按 (profile, id) 幂等批量写入或更新文件索引."""
        if not entries:
            return 0
        total = 0
        async with self._session_factory() as session:
            for start in range(0, len(entries), _UPSERT_BATCH_SIZE):
                batch = entries[start : start + _UPSERT_BATCH_SIZE]
                rows = [_entry_to_row(item) for item in batch]
                stmt = sqlite_insert(CloudFile).values(rows)
                excluded = stmt.excluded
                stmt = stmt.on_conflict_do_update(
                    index_elements=[CloudFile.profile, CloudFile.id],
                    set_={
                        "parent_id": excluded.parent_id,
                        "path": excluded.path,
                        "name": excluded.name,
                        "kind": excluded.kind,
                        "size_bytes": excluded.size_bytes,
                        "mime_type": excluded.mime_type,
                        "hash": excluded.hash,
                        "source_url": excluded.source_url,
                        "source_task_id": excluded.source_task_id,
                        "duration_sec": excluded.duration_sec,
                        "width": excluded.width,
                        "height": excluded.height,
                        "starred": excluded.starred,
                        "trashed": excluded.trashed,
                        "cloud_created_at": excluded.cloud_created_at,
                        "cloud_modified_at": excluded.cloud_modified_at,
                        "raw_data": excluded.raw_data,
                        "last_seen_at": excluded.last_seen_at,
                    },
                )
                await session.execute(stmt)
                total += len(rows)
            await session.commit()
        return total

    async def mark_missing_trashed(
        self,
        *,
        profile: str = "default",
        root_path: str = "/",
        seen_before: datetime,
    ) -> int:
        """将指定路径前缀下本次未扫描到的活跃记录标记为 trashed."""
        normalized_root = _normalize_root(root_path)
        stmt = (
            update(CloudFile)
            .where(
                CloudFile.profile == profile,
                CloudFile.trashed.is_(False),
                CloudFile.last_seen_at < seen_before,
            )
            .values(trashed=True)
        )
        if normalized_root != "/":
            escaped = _escape_like(normalized_root)
            stmt = stmt.where(
                or_(
                    CloudFile.path == normalized_root,
                    CloudFile.path.like(f"{escaped}/%", escape="\\"),
                )
            )
        async with self._session_factory() as session:
            result = await session.execute(stmt)
            await session.commit()
            if isinstance(result, CursorResult):
                return max(0, result.rowcount)
            return 0

    async def get_file(self, file_id: str, *, profile: str = "default") -> CloudFile | None:
        """按主键查询单条记录."""
        async with self._session_factory() as session:
            return await session.get(CloudFile, (profile, file_id))

    async def get_by_path(self, path: str, *, profile: str = "default") -> CloudFile | None:
        """按完整云端路径查询本地索引记录（优先返回未移除的记录）."""
        normalized = _normalize_root(path)
        stmt = (
            select(CloudFile)
            .where(CloudFile.profile == profile, CloudFile.path == normalized)
            .order_by(CloudFile.trashed.asc(), CloudFile.last_seen_at.desc())
            .limit(1)
        )
        async with self._session_factory() as session:
            return await session.scalar(stmt)

    async def list_tree_rows(
        self,
        *,
        profile: str = "default",
        root_path: str = "/",
        include_trashed: bool = False,
    ) -> list[CatalogTreeRow]:
        """投影查询树节点所需轻量字段（跳过 raw_data）."""
        normalized_root = _normalize_root(root_path)
        stmt = select(
            CloudFile.id,
            CloudFile.parent_id,
            CloudFile.path,
            CloudFile.name,
            CloudFile.kind,
            CloudFile.size_bytes,
        ).where(CloudFile.profile == profile)
        if not include_trashed:
            stmt = stmt.where(CloudFile.trashed.is_(False))
        if normalized_root != "/":
            escaped = _escape_like(normalized_root)
            stmt = stmt.where(CloudFile.path.like(f"{escaped}/%", escape="\\"))
        stmt = stmt.order_by(CloudFile.path)
        async with self._session_factory() as session:
            rows = (await session.execute(stmt)).all()
        return [
            CatalogTreeRow(
                id=row.id,
                parent_id=row.parent_id,
                path=row.path,
                name=row.name,
                kind=row.kind,
                size_bytes=row.size_bytes,
            )
            for row in rows
        ]

    async def search(
        self,
        query: str,
        *,
        profile: str = "default",
        kind: Literal["file", "folder"] | None = None,
        include_trashed: bool = False,
        limit: int = 50,
    ) -> list[CloudFile]:
        """按关键字模糊搜索名称、路径或来源链接."""
        keyword = query.strip()
        if not keyword:
            raise ValueError("搜索关键词不能为空")
        pattern = f"%{_escape_like(keyword)}%"
        stmt = select(CloudFile).where(
            CloudFile.profile == profile,
            or_(
                CloudFile.name.ilike(pattern, escape="\\"),
                CloudFile.path.ilike(pattern, escape="\\"),
                CloudFile.source_url.ilike(pattern, escape="\\"),
            ),
        )
        if not include_trashed:
            stmt = stmt.where(CloudFile.trashed.is_(False))
        if kind is not None:
            stmt = stmt.where(CloudFile.kind == kind)
        stmt = stmt.order_by(CloudFile.path).limit(max(1, limit))
        async with self._session_factory() as session:
            result = await session.scalars(stmt)
            return list(result)

    async def find_by_source_url(
        self,
        url: str,
        *,
        profile: str = "default",
        include_trashed: bool = False,
    ) -> list[CloudFile]:
        """按来源链接精确查找已保存的文件."""
        target = url.strip()
        if not target:
            raise ValueError("来源链接不能为空")
        stmt = select(CloudFile).where(
            CloudFile.profile == profile,
            CloudFile.source_url == target,
        )
        if not include_trashed:
            stmt = stmt.where(CloudFile.trashed.is_(False))
        stmt = stmt.order_by(CloudFile.path)
        async with self._session_factory() as session:
            result = await session.scalars(stmt)
            return list(result)

    async def find_duplicates(
        self,
        *,
        by: Literal["hash", "source_url"] = "hash",
        profile: str = "default",
    ) -> dict[str, list[CloudFile]]:
        """查找同一 hash 或 source_url 存在多份的非空文件组."""
        column = CloudFile.hash if by == "hash" else CloudFile.source_url
        dup_keys_stmt = (
            select(column)
            .where(
                CloudFile.profile == profile,
                CloudFile.trashed.is_(False),
                CloudFile.kind == "file",
                column.is_not(None),
                column != "",
            )
            .group_by(column)
            .having(func.count() > 1)
        )
        stmt = (
            select(CloudFile)
            .where(
                CloudFile.profile == profile,
                CloudFile.trashed.is_(False),
                CloudFile.kind == "file",
                column.in_(dup_keys_stmt),
            )
            .order_by(column, CloudFile.path)
        )
        async with self._session_factory() as session:
            rows = list(await session.scalars(stmt))
        grouped: dict[str, list[CloudFile]] = defaultdict(list)
        for row in rows:
            key = row.hash if by == "hash" else row.source_url
            if key:
                grouped[key].append(row)
        return dict(grouped)

    async def get_stats(self, *, profile: str = "default") -> CatalogStats:
        """统计指定 profile 的本地索引概况."""
        async with self._session_factory() as session:
            files = int(
                await session.scalar(
                    select(func.count())
                    .select_from(CloudFile)
                    .where(
                        CloudFile.profile == profile,
                        CloudFile.trashed.is_(False),
                        CloudFile.kind == "file",
                    )
                )
                or 0
            )
            folders = int(
                await session.scalar(
                    select(func.count())
                    .select_from(CloudFile)
                    .where(
                        CloudFile.profile == profile,
                        CloudFile.trashed.is_(False),
                        CloudFile.kind == "folder",
                    )
                )
                or 0
            )
            trashed = int(
                await session.scalar(
                    select(func.count())
                    .select_from(CloudFile)
                    .where(
                        CloudFile.profile == profile,
                        CloudFile.trashed.is_(True),
                    )
                )
                or 0
            )
            total_bytes = int(
                await session.scalar(
                    select(func.coalesce(func.sum(CloudFile.size_bytes), 0)).where(
                        CloudFile.profile == profile,
                        CloudFile.trashed.is_(False),
                        CloudFile.kind == "file",
                    )
                )
                or 0
            )
            last_sync = await session.scalar(
                select(SyncRun)
                .where(SyncRun.profile == profile, SyncRun.status == "succeeded")
                .order_by(SyncRun.finished_at.desc())
                .limit(1)
            )
        return CatalogStats(
            profile=profile,
            files=files,
            folders=folders,
            trashed=trashed,
            total_bytes=total_bytes,
            last_sync=last_sync,
        )

    async def create_sync_run(
        self,
        *,
        profile: str = "default",
        root_path: str = "/",
    ) -> SyncRun:
        """创建同步批次记录."""
        run = SyncRun(
            id=str(uuid.uuid4()),
            profile=profile,
            root_path=_normalize_root(root_path),
            status="running",
            started_at=utcnow(),
        )
        async with self._session_factory() as session:
            session.add(run)
            await session.commit()
            await session.refresh(run)
            return run

    async def finish_sync_run(
        self,
        run_id: str,
        *,
        status: Literal["succeeded", "failed"],
        scanned_files: int = 0,
        scanned_folders: int = 0,
        marked_trashed: int = 0,
        error: str | None = None,
    ) -> None:
        """更新同步批次结束状态."""
        async with self._session_factory() as session:
            await session.execute(
                update(SyncRun)
                .where(SyncRun.id == run_id)
                .values(
                    status=status,
                    scanned_files=scanned_files,
                    scanned_folders=scanned_folders,
                    marked_trashed=marked_trashed,
                    error=error,
                    finished_at=utcnow(),
                )
            )
            await session.commit()


def _entry_to_row(entry: CatalogEntry) -> dict[str, Any]:
    return {
        "profile": entry.profile,
        "id": entry.id,
        "parent_id": entry.parent_id,
        "path": entry.path,
        "name": entry.name,
        "kind": entry.kind,
        "size_bytes": entry.size_bytes,
        "mime_type": entry.mime_type,
        "hash": entry.hash,
        "source_url": entry.source_url,
        "source_task_id": entry.source_task_id,
        "duration_sec": entry.duration_sec,
        "width": entry.width,
        "height": entry.height,
        "starred": entry.starred,
        "trashed": entry.trashed,
        "cloud_created_at": entry.cloud_created_at,
        "cloud_modified_at": entry.cloud_modified_at,
        "raw_data": entry.raw_data,
        "last_seen_at": entry.last_seen_at,
    }


def _normalize_root(root_path: str) -> str:
    stripped = root_path.strip()
    if not stripped or stripped == "/":
        return "/"
    return "/" + stripped.strip("/")


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
