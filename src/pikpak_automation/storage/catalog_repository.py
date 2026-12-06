"""云端文件本地索引仓储（冷热分离双表：cloud_nodes + cloud_file_details）."""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import CursorResult, exists, func, or_, select, text, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from .models import CloudFileDetail, CloudNode, SyncRun, utcnow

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
    source_type: str = "upload"
    source_platform: str | None = None
    source_url: str | None = None
    original_share_id: str | None = None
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
class CatalogRecord:
    """联表查询后的完整文件/目录视图."""

    profile: str
    id: str
    parent_id: str
    path: str
    name: str
    kind: str
    size_bytes: int
    trashed: bool
    last_seen_at: datetime
    mime_type: str | None = None
    hash: str | None = None
    source_type: str = "upload"
    source_platform: str | None = None
    source_url: str | None = None
    original_share_id: str | None = None
    source_task_id: str | None = None
    duration_sec: int | None = None
    width: int | None = None
    height: int | None = None
    starred: bool = False
    cloud_created_at: datetime | None = None
    cloud_modified_at: datetime | None = None
    raw_data: dict[str, Any] = field(default_factory=dict)
    detail_synced_at: datetime | None = None


def normalize_source_url(url: str) -> str:
    """将来源链接归一化用于去重比较: 统一 http/https 协议头并去除末尾多余斜杠."""
    stripped = url.strip()
    lowered = stripped.lower()
    if lowered.startswith(("http://", "https://")):
        rest = stripped.split("://", 1)[1].rstrip("/")
        return f"https://{rest}"
    return stripped


def source_url_variants(url: str) -> list[str]:
    """生成来源链接的等价查询变体（兼容 http/https 与末尾斜杠差异）."""
    stripped = url.strip()
    if not stripped:
        return []
    lowered = stripped.lower()
    if not lowered.startswith(("http://", "https://")):
        return [stripped]
    rest = stripped.split("://", 1)[1]
    rest_no_slash = rest.rstrip("/")
    candidates = [
        stripped,
        f"http://{rest}",
        f"https://{rest}",
        f"http://{rest_no_slash}",
        f"https://{rest_no_slash}",
    ]
    return list(dict.fromkeys(candidates))


@dataclass(frozen=True, slots=True)
class CatalogStats:
    """本地索引库统计汇总."""

    profile: str
    files: int
    folders: int
    trashed: int
    total_bytes: int
    by_source_type: dict[str, int] = field(default_factory=dict)
    last_sync: SyncRun | None = None


@dataclass(frozen=True, slots=True)
class FolderStat:
    """某个目录(如作者/模特文件夹)下的文件汇总."""

    path: str
    name: str
    files: int
    total_bytes: int
    last_modified: datetime | None = None


@dataclass(frozen=True, slots=True)
class CatalogTreeRow:
    """用于组装本地目录树的轻量投影行（仅查窄表，不含 raw_data）."""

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
        """按 (profile, id) 幂等批量写入或更新双表索引."""
        if not entries:
            return 0
        total = 0
        async with self._session_factory() as session:
            for start in range(0, len(entries), _UPSERT_BATCH_SIZE):
                batch = entries[start : start + _UPSERT_BATCH_SIZE]
                node_rows = [_entry_to_node_row(item) for item in batch]
                node_stmt = sqlite_insert(CloudNode).values(node_rows)
                node_exc = node_stmt.excluded
                node_stmt = node_stmt.on_conflict_do_update(
                    index_elements=[CloudNode.profile, CloudNode.id],
                    set_={
                        "parent_id": node_exc.parent_id,
                        "path": node_exc.path,
                        "name": node_exc.name,
                        "kind": node_exc.kind,
                        "size_bytes": node_exc.size_bytes,
                        "trashed": node_exc.trashed,
                        "last_seen_at": node_exc.last_seen_at,
                    },
                )
                await session.execute(node_stmt)

                detail_rows = [_entry_to_detail_row(item) for item in batch]
                detail_stmt = sqlite_insert(CloudFileDetail).values(detail_rows)
                detail_exc = detail_stmt.excluded
                detail_stmt = detail_stmt.on_conflict_do_update(
                    index_elements=[CloudFileDetail.profile, CloudFileDetail.id],
                    set_={
                        "mime_type": detail_exc.mime_type,
                        "hash": detail_exc.hash,
                        "source_type": detail_exc.source_type,
                        "source_platform": detail_exc.source_platform,
                        "source_url": detail_exc.source_url,
                        "original_share_id": detail_exc.original_share_id,
                        "source_task_id": detail_exc.source_task_id,
                        "duration_sec": detail_exc.duration_sec,
                        "width": detail_exc.width,
                        "height": detail_exc.height,
                        "starred": detail_exc.starred,
                        "cloud_created_at": detail_exc.cloud_created_at,
                        "cloud_modified_at": detail_exc.cloud_modified_at,
                        "raw_data": detail_exc.raw_data,
                        "detail_synced_at": detail_exc.detail_synced_at,
                    },
                )
                await session.execute(detail_stmt)
                await _sync_fts_batch(session, batch)
                total += len(batch)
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
            update(CloudNode)
            .where(
                CloudNode.profile == profile,
                CloudNode.trashed.is_(False),
                CloudNode.last_seen_at < seen_before,
            )
            .values(trashed=True)
        )
        if normalized_root != "/":
            escaped = _escape_like(normalized_root)
            stmt = stmt.where(
                or_(
                    CloudNode.path == normalized_root,
                    CloudNode.path.like(f"{escaped}/%", escape="\\"),
                )
            )
        async with self._session_factory() as session:
            result = await session.execute(stmt)
            await session.commit()
            if isinstance(result, CursorResult):
                return max(0, result.rowcount)
            return 0

    async def get_file(self, file_id: str, *, profile: str = "default") -> CatalogRecord | None:
        """按主键联表查询单条完整记录."""
        stmt = (
            select(CloudNode, CloudFileDetail)
            .outerjoin(
                CloudFileDetail,
                (CloudNode.profile == CloudFileDetail.profile)
                & (CloudNode.id == CloudFileDetail.id),
            )
            .where(CloudNode.profile == profile, CloudNode.id == file_id)
            .limit(1)
        )
        async with self._session_factory() as session:
            row = (await session.execute(stmt)).first()
        return _pair_to_record(row[0], row[1]) if row is not None else None

    async def get_by_path(self, path: str, *, profile: str = "default") -> CatalogRecord | None:
        """按完整云端路径联表查询本地索引记录（优先返回未移除的记录）."""
        normalized = _normalize_root(path)
        stmt = (
            select(CloudNode, CloudFileDetail)
            .outerjoin(
                CloudFileDetail,
                (CloudNode.profile == CloudFileDetail.profile)
                & (CloudNode.id == CloudFileDetail.id),
            )
            .where(CloudNode.profile == profile, CloudNode.path == normalized)
            .order_by(CloudNode.trashed.asc(), CloudNode.last_seen_at.desc())
            .limit(1)
        )
        async with self._session_factory() as session:
            row = (await session.execute(stmt)).first()
        return _pair_to_record(row[0], row[1]) if row is not None else None

    async def list_tree_rows(
        self,
        *,
        profile: str = "default",
        root_path: str = "/",
        include_trashed: bool = False,
    ) -> list[CatalogTreeRow]:
        """投影查询树节点所需轻量字段（仅查窄表，跳过宽表与 raw_data）."""
        normalized_root = _normalize_root(root_path)
        stmt = select(
            CloudNode.id,
            CloudNode.parent_id,
            CloudNode.path,
            CloudNode.name,
            CloudNode.kind,
            CloudNode.size_bytes,
        ).where(CloudNode.profile == profile)
        if not include_trashed:
            stmt = stmt.where(CloudNode.trashed.is_(False))
        if normalized_root != "/":
            escaped = _escape_like(normalized_root)
            stmt = stmt.where(CloudNode.path.like(f"{escaped}/%", escape="\\"))
        stmt = stmt.order_by(CloudNode.path)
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
        source_type: str | None = None,
        under: str | None = None,
        min_size_bytes: int | None = None,
        max_size_bytes: int | None = None,
        min_duration: int | None = None,
        min_height: int | None = None,
        include_trashed: bool = False,
        limit: int = 50,
    ) -> list[CatalogRecord]:
        """优先使用 SQLite FTS5 全文索引检索，未命中或不可用时回退 ILIKE 模糊匹配."""
        keyword = query.strip()
        if not keyword:
            raise ValueError("搜索关键词不能为空")
        under_clause = _under_clause(under)

        fts_ids = await self._search_fts_ids(keyword, profile=profile, limit=limit * 4)
        if fts_ids:
            stmt = (
                select(CloudNode, CloudFileDetail)
                .outerjoin(
                    CloudFileDetail,
                    (CloudNode.profile == CloudFileDetail.profile)
                    & (CloudNode.id == CloudFileDetail.id),
                )
                .where(CloudNode.profile == profile, CloudNode.id.in_(fts_ids))
            )
            if not include_trashed:
                stmt = stmt.where(CloudNode.trashed.is_(False))
            if kind is not None:
                stmt = stmt.where(CloudNode.kind == kind)
            if source_type is not None:
                stmt = stmt.where(CloudFileDetail.source_type == source_type)
            if under_clause is not None:
                stmt = stmt.where(under_clause)
            if min_size_bytes is not None:
                stmt = stmt.where(CloudNode.size_bytes >= min_size_bytes)
            if max_size_bytes is not None:
                stmt = stmt.where(CloudNode.size_bytes <= max_size_bytes)
            if min_duration is not None:
                stmt = stmt.where(CloudFileDetail.duration_sec >= min_duration)
            if min_height is not None:
                stmt = stmt.where(CloudFileDetail.height >= min_height)
            stmt = stmt.order_by(CloudNode.path).limit(max(1, limit))
            async with self._session_factory() as session:
                rows = (await session.execute(stmt)).all()
            if rows:
                return [_pair_to_record(node, detail) for node, detail in rows]

        pattern = f"%{_escape_like(keyword)}%"
        stmt = (
            select(CloudNode, CloudFileDetail)
            .outerjoin(
                CloudFileDetail,
                (CloudNode.profile == CloudFileDetail.profile)
                & (CloudNode.id == CloudFileDetail.id),
            )
            .where(
                CloudNode.profile == profile,
                or_(
                    CloudNode.name.ilike(pattern, escape="\\"),
                    CloudNode.path.ilike(pattern, escape="\\"),
                    CloudFileDetail.source_url.ilike(pattern, escape="\\"),
                ),
            )
        )
        if not include_trashed:
            stmt = stmt.where(CloudNode.trashed.is_(False))
        if kind is not None:
            stmt = stmt.where(CloudNode.kind == kind)
        if source_type is not None:
            stmt = stmt.where(CloudFileDetail.source_type == source_type)
        if under_clause is not None:
            stmt = stmt.where(under_clause)
        if min_size_bytes is not None:
            stmt = stmt.where(CloudNode.size_bytes >= min_size_bytes)
        if max_size_bytes is not None:
            stmt = stmt.where(CloudNode.size_bytes <= max_size_bytes)
        if min_duration is not None:
            stmt = stmt.where(CloudFileDetail.duration_sec >= min_duration)
        if min_height is not None:
            stmt = stmt.where(CloudFileDetail.height >= min_height)
        stmt = stmt.order_by(CloudNode.path).limit(max(1, limit))
        async with self._session_factory() as session:
            rows = (await session.execute(stmt)).all()
        return [_pair_to_record(node, detail) for node, detail in rows]

    async def _search_fts_ids(
        self,
        keyword: str,
        *,
        profile: str,
        limit: int,
    ) -> list[str]:
        if len(keyword) < 2:
            return []
        safe_phrase = '"' + keyword.replace('"', '""') + '"'
        try:
            async with self._session_factory() as session:
                rows = (
                    await session.execute(
                        text(
                            "SELECT id FROM cloud_files_fts "
                            "WHERE profile = :profile AND cloud_files_fts MATCH :q "
                            "LIMIT :limit"
                        ),
                        {"profile": profile, "q": safe_phrase, "limit": max(1, limit)},
                    )
                ).all()
            return [str(row[0]) for row in rows]
        except OperationalError:
            return []

    async def find_by_source_url(
        self,
        url: str,
        *,
        profile: str = "default",
        include_trashed: bool = False,
    ) -> list[CatalogRecord]:
        """按来源链接查找已保存的文件（兼容 http/https 协议与末尾斜杠差异）."""
        variants = source_url_variants(url)
        if not variants:
            raise ValueError("来源链接不能为空")
        stmt = (
            select(CloudNode, CloudFileDetail)
            .join(
                CloudFileDetail,
                (CloudNode.profile == CloudFileDetail.profile)
                & (CloudNode.id == CloudFileDetail.id),
            )
            .where(
                CloudNode.profile == profile,
                CloudFileDetail.source_url.in_(variants),
            )
        )
        if not include_trashed:
            stmt = stmt.where(CloudNode.trashed.is_(False))
        stmt = stmt.order_by(CloudNode.path)
        async with self._session_factory() as session:
            rows = (await session.execute(stmt)).all()
        return [_pair_to_record(node, detail) for node, detail in rows]

    async def find_by_video_id(
        self,
        video_id: str,
        *,
        profile: str = "default",
        include_trashed: bool = False,
    ) -> list[CatalogRecord]:
        """按平台唯一 video_id 查找文件名已规范化保存的文件."""
        cleaned = video_id.strip()
        if not cleaned:
            return []
        pattern = f"%_{_escape_like(cleaned)}%"
        stmt = (
            select(CloudNode, CloudFileDetail)
            .outerjoin(
                CloudFileDetail,
                (CloudNode.profile == CloudFileDetail.profile)
                & (CloudNode.id == CloudFileDetail.id),
            )
            .where(
                CloudNode.profile == profile,
                CloudNode.kind == "file",
                CloudNode.name.like(pattern, escape="\\"),
            )
        )
        if not include_trashed:
            stmt = stmt.where(CloudNode.trashed.is_(False))
        stmt = stmt.order_by(CloudNode.path)
        async with self._session_factory() as session:
            rows = (await session.execute(stmt)).all()
        from ..adapters.ytdlp.client import extract_standard_video_id

        return [
            _pair_to_record(node, detail)
            for node, detail in rows
            if extract_standard_video_id(node.name) == cleaned
        ]

    async def update_file_name(
        self,
        file_id: str,
        new_name: str,
        *,
        profile: str = "default",
    ) -> bool:
        """在本地索引库中同步更新文件名称与路径."""
        async with self._session_factory() as session:
            node = await session.get(CloudNode, (profile, file_id))
            if node is None:
                return False
            old_path = node.path.rstrip("/")
            parent_path = old_path.rsplit("/", 1)[0] if "/" in old_path else ""
            node.name = new_name
            node.path = f"{parent_path}/{new_name}" if parent_path else f"/{new_name}"
            node.last_seen_at = utcnow()
            await session.commit()
            return True

    async def find_duplicates(
        self,
        *,
        by: Literal["hash", "source_url"] = "hash",
        profile: str = "default",
        under: str | None = None,
    ) -> dict[str, list[CatalogRecord]]:
        """查找同一 hash 或 source_url 存在多份的非空文件组(可限定目录范围)."""
        column = CloudFileDetail.hash if by == "hash" else CloudFileDetail.source_url
        under_clause = _under_clause(under)
        dup_keys_stmt = (
            select(column)
            .join(
                CloudNode,
                (CloudNode.profile == CloudFileDetail.profile)
                & (CloudNode.id == CloudFileDetail.id),
            )
            .where(
                CloudNode.profile == profile,
                CloudNode.trashed.is_(False),
                CloudNode.kind == "file",
                column.is_not(None),
                column != "",
            )
            .group_by(column)
            .having(func.count() > 1)
        )
        if under_clause is not None:
            dup_keys_stmt = dup_keys_stmt.where(under_clause)
        stmt = (
            select(CloudNode, CloudFileDetail)
            .join(
                CloudFileDetail,
                (CloudNode.profile == CloudFileDetail.profile)
                & (CloudNode.id == CloudFileDetail.id),
            )
            .where(
                CloudNode.profile == profile,
                CloudNode.trashed.is_(False),
                CloudNode.kind == "file",
                column.in_(dup_keys_stmt),
            )
            .order_by(column, CloudNode.path)
        )
        if under_clause is not None:
            stmt = stmt.where(under_clause)
        async with self._session_factory() as session:
            rows = (await session.execute(stmt)).all()
        grouped: dict[str, list[CatalogRecord]] = defaultdict(list)
        for node, detail in rows:
            key = detail.hash if by == "hash" else detail.source_url
            if key:
                grouped[key].append(_pair_to_record(node, detail))
        return dict(grouped)

    async def query_files(
        self,
        *,
        profile: str = "default",
        under: str | None = None,
        max_height: int | None = None,
        max_duration: int | None = None,
    ) -> list[CatalogRecord]:
        """查询活跃文件: height < max_height 且/或 duration < max_duration(缺失元数据不命中)."""
        stmt = (
            select(CloudNode, CloudFileDetail)
            .join(
                CloudFileDetail,
                (CloudNode.profile == CloudFileDetail.profile)
                & (CloudNode.id == CloudFileDetail.id),
            )
            .where(
                CloudNode.profile == profile,
                CloudNode.kind == "file",
                CloudNode.trashed.is_(False),
            )
        )
        under_clause = _under_clause(under)
        if under_clause is not None:
            stmt = stmt.where(under_clause)
        if max_height is not None:
            stmt = stmt.where(
                CloudFileDetail.height.is_not(None), CloudFileDetail.height < max_height
            )
        if max_duration is not None:
            stmt = stmt.where(
                CloudFileDetail.duration_sec.is_not(None),
                CloudFileDetail.duration_sec < max_duration,
            )
        stmt = stmt.order_by(CloudNode.path)
        async with self._session_factory() as session:
            rows = (await session.execute(stmt)).all()
        return [_pair_to_record(node, detail) for node, detail in rows]

    async def list_empty_folders(
        self,
        *,
        profile: str = "default",
        under: str | None = None,
    ) -> list[CatalogRecord]:
        """列出没有任何活跃子节点的目录(需先完整 catalog sync, 否则未扫描目录会被误判为空)."""
        child = aliased(CloudNode)
        has_child = exists().where(
            child.profile == CloudNode.profile,
            child.parent_id == CloudNode.id,
            child.trashed.is_(False),
        )
        stmt = (
            select(CloudNode, CloudFileDetail)
            .outerjoin(
                CloudFileDetail,
                (CloudNode.profile == CloudFileDetail.profile)
                & (CloudNode.id == CloudFileDetail.id),
            )
            .where(
                CloudNode.profile == profile,
                CloudNode.kind == "folder",
                CloudNode.trashed.is_(False),
                ~has_child,
            )
        )
        under_clause = _under_clause(under)
        if under_clause is not None:
            stmt = stmt.where(under_clause)
        stmt = stmt.order_by(CloudNode.path)
        async with self._session_factory() as session:
            rows = (await session.execute(stmt)).all()
        return [_pair_to_record(node, detail) for node, detail in rows]

    async def folder_stats(
        self,
        *,
        profile: str = "default",
        root_path: str = "/",
        depth: int = 1,
        include_trashed: bool = False,
    ) -> list[FolderStat]:
        """按 root_path 下第 depth 级子目录聚合文件数/大小/最近修改时间.

        例如 root=/Pornhub, depth=1 即按"模特文件夹"统计; 直属 root 的文件归入 root 自身.
        """
        if depth < 1:
            raise ValueError("depth 必须 >= 1")
        root = _normalize_root(root_path)
        stmt = (
            select(CloudNode.path, CloudNode.size_bytes, CloudFileDetail.cloud_modified_at)
            .outerjoin(
                CloudFileDetail,
                (CloudNode.profile == CloudFileDetail.profile)
                & (CloudNode.id == CloudFileDetail.id),
            )
            .where(CloudNode.profile == profile, CloudNode.kind == "file")
        )
        if not include_trashed:
            stmt = stmt.where(CloudNode.trashed.is_(False))
        under_clause = _under_clause(root)
        if under_clause is not None:
            stmt = stmt.where(under_clause)
        async with self._session_factory() as session:
            rows = (await session.execute(stmt)).all()

        prefix = "" if root == "/" else root
        buckets: dict[str, list[Any]] = {}
        for path, size, modified in rows:
            rel = path[len(prefix) :].strip("/")
            parts = rel.split("/")
            key = root if len(parts) - 1 < depth else f"{prefix}/{'/'.join(parts[:depth])}"
            bucket = buckets.setdefault(key, [0, 0, None])
            bucket[0] += 1
            bucket[1] += int(size or 0)
            if modified is not None and (bucket[2] is None or modified > bucket[2]):
                bucket[2] = modified
        return [
            FolderStat(
                path=key,
                name=key.rsplit("/", 1)[-1] or "/",
                files=v[0],
                total_bytes=v[1],
                last_modified=v[2],
            )
            for key, v in buckets.items()
        ]

    async def get_stats(self, *, profile: str = "default") -> CatalogStats:
        """统计指定 profile 的本地索引概况."""
        async with self._session_factory() as session:
            files = int(
                await session.scalar(
                    select(func.count())
                    .select_from(CloudNode)
                    .where(
                        CloudNode.profile == profile,
                        CloudNode.trashed.is_(False),
                        CloudNode.kind == "file",
                    )
                )
                or 0
            )
            folders = int(
                await session.scalar(
                    select(func.count())
                    .select_from(CloudNode)
                    .where(
                        CloudNode.profile == profile,
                        CloudNode.trashed.is_(False),
                        CloudNode.kind == "folder",
                    )
                )
                or 0
            )
            trashed = int(
                await session.scalar(
                    select(func.count())
                    .select_from(CloudNode)
                    .where(
                        CloudNode.profile == profile,
                        CloudNode.trashed.is_(True),
                    )
                )
                or 0
            )
            total_bytes = int(
                await session.scalar(
                    select(func.coalesce(func.sum(CloudNode.size_bytes), 0)).where(
                        CloudNode.profile == profile,
                        CloudNode.trashed.is_(False),
                        CloudNode.kind == "file",
                    )
                )
                or 0
            )
            source_rows = (
                await session.execute(
                    select(CloudFileDetail.source_type, func.count())
                    .join(
                        CloudNode,
                        (CloudNode.profile == CloudFileDetail.profile)
                        & (CloudNode.id == CloudFileDetail.id),
                    )
                    .where(
                        CloudNode.profile == profile,
                        CloudNode.trashed.is_(False),
                        CloudNode.kind == "file",
                    )
                    .group_by(CloudFileDetail.source_type)
                )
            ).all()
            by_source_type = {str(src): int(cnt) for src, cnt in source_rows}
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
            by_source_type=by_source_type,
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

    async def get_last_failed_sync_run(
        self,
        *,
        profile: str = "default",
        root_path: str = "/",
    ) -> SyncRun | None:
        """获取指定 profile 与路径最近一次失败的同步记录."""
        stmt = (
            select(SyncRun)
            .where(
                SyncRun.profile == profile,
                SyncRun.root_path == _normalize_root(root_path),
                SyncRun.status == "failed",
            )
            .order_by(SyncRun.started_at.desc())
            .limit(1)
        )
        async with self._session_factory() as session:
            return await session.scalar(stmt)

    async def list_recent_folder_ids(
        self,
        *,
        profile: str = "default",
        since: datetime,
    ) -> set[str]:
        """列出指定时间之后已有子节点落库的目录 ID（说明该目录已被扫描）."""
        stmt = (
            select(CloudNode.parent_id)
            .where(
                CloudNode.profile == profile,
                CloudNode.parent_id != "",
                CloudNode.last_seen_at >= since,
            )
            .distinct()
        )
        async with self._session_factory() as session:
            rows = (await session.scalars(stmt)).all()
        return set(rows)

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


def _entry_to_node_row(entry: CatalogEntry) -> dict[str, Any]:
    return {
        "profile": entry.profile,
        "id": entry.id,
        "parent_id": entry.parent_id,
        "path": entry.path,
        "name": entry.name,
        "kind": entry.kind,
        "size_bytes": entry.size_bytes,
        "trashed": entry.trashed,
        "last_seen_at": entry.last_seen_at,
    }


def _entry_to_detail_row(entry: CatalogEntry) -> dict[str, Any]:
    return {
        "profile": entry.profile,
        "id": entry.id,
        "mime_type": entry.mime_type,
        "hash": entry.hash,
        "source_type": entry.source_type,
        "source_platform": entry.source_platform,
        "source_url": entry.source_url,
        "original_share_id": entry.original_share_id,
        "source_task_id": entry.source_task_id,
        "duration_sec": entry.duration_sec,
        "width": entry.width,
        "height": entry.height,
        "starred": entry.starred,
        "cloud_created_at": entry.cloud_created_at,
        "cloud_modified_at": entry.cloud_modified_at,
        "raw_data": entry.raw_data,
        "detail_synced_at": entry.last_seen_at,
    }


def _pair_to_record(node: CloudNode, detail: CloudFileDetail | None) -> CatalogRecord:
    if detail is None:
        return CatalogRecord(
            profile=node.profile,
            id=node.id,
            parent_id=node.parent_id,
            path=node.path,
            name=node.name,
            kind=node.kind,
            size_bytes=node.size_bytes,
            trashed=node.trashed,
            last_seen_at=node.last_seen_at,
        )
    return CatalogRecord(
        profile=node.profile,
        id=node.id,
        parent_id=node.parent_id,
        path=node.path,
        name=node.name,
        kind=node.kind,
        size_bytes=node.size_bytes,
        trashed=node.trashed,
        last_seen_at=node.last_seen_at,
        mime_type=detail.mime_type,
        hash=detail.hash,
        source_type=detail.source_type,
        source_platform=detail.source_platform,
        source_url=detail.source_url,
        original_share_id=detail.original_share_id,
        source_task_id=detail.source_task_id,
        duration_sec=detail.duration_sec,
        width=detail.width,
        height=detail.height,
        starred=detail.starred,
        cloud_created_at=detail.cloud_created_at,
        cloud_modified_at=detail.cloud_modified_at,
        raw_data=detail.raw_data,
        detail_synced_at=detail.detail_synced_at,
    )


def _normalize_root(root_path: str) -> str:
    stripped = root_path.strip()
    if not stripped or stripped == "/":
        return "/"
    return "/" + stripped.strip("/")


def _under_clause(root_path: str | None):
    """构造 "路径位于 root 之下(含自身)" 的过滤条件, 根目录或为空返回 None."""
    if root_path is None:
        return None
    root = _normalize_root(root_path)
    if root == "/":
        return None
    escaped = _escape_like(root)
    return or_(CloudNode.path == root, CloudNode.path.like(f"{escaped}/%", escape="\\"))


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


async def _sync_fts_batch(session: AsyncSession, batch: Sequence[CatalogEntry]) -> None:
    try:
        for item in batch:
            await session.execute(
                text("DELETE FROM cloud_files_fts WHERE profile = :profile AND id = :id"),
                {"profile": item.profile, "id": item.id},
            )
            await session.execute(
                text(
                    "INSERT INTO cloud_files_fts(profile, id, name, path, source_url) "
                    "VALUES (:profile, :id, :name, :path, :source_url)"
                ),
                {
                    "profile": item.profile,
                    "id": item.id,
                    "name": item.name,
                    "path": item.path,
                    "source_url": item.source_url or "",
                },
            )
    except OperationalError:
        pass
