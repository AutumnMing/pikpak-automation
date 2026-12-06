"""待重命名任务仓储, 封装 PendingRename 的入队、查询与状态流转."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from .models import PendingRename, utcnow


class RenameRepository:
    """基于 SQLAlchemy AsyncSession 的待重命名记录仓储."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def enqueue(
        self,
        *,
        task_id: str,
        profile: str = "default",
        platform: str = "",
        video_id: str,
        target_stem: str,
        folder_id: str | None = None,
        source_url: str | None = None,
    ) -> PendingRename:
        """写入或重置一条待重命名记录."""
        now = utcnow()
        insert_stmt = sqlite_insert(PendingRename).values(
            task_id=task_id,
            profile=profile,
            platform=platform,
            video_id=video_id,
            target_stem=target_stem,
            folder_id=folder_id,
            source_url=source_url,
            status="pending",
            file_id=None,
            new_name=None,
            error=None,
            created_at=now,
            updated_at=now,
        )
        exc = insert_stmt.excluded
        upsert_stmt = insert_stmt.on_conflict_do_update(
            index_elements=[PendingRename.task_id],
            set_={
                "profile": exc.profile,
                "platform": exc.platform,
                "video_id": exc.video_id,
                "target_stem": exc.target_stem,
                "folder_id": exc.folder_id,
                "source_url": exc.source_url,
                "status": "pending",
                "file_id": None,
                "new_name": None,
                "error": None,
                "updated_at": now,
            },
        )
        async with self._session_factory() as session:
            await session.execute(upsert_stmt)
            await session.commit()
            row = await session.get(PendingRename, task_id)
            assert row is not None
            return row

    async def get(self, task_id: str) -> PendingRename | None:
        """按 task_id 查询记录."""
        async with self._session_factory() as session:
            return await session.get(PendingRename, task_id)

    async def list_pending(
        self,
        *,
        profile: str | None = None,
        limit: int = 100,
    ) -> list[PendingRename]:
        """列出待处理的重命名记录."""
        stmt = select(PendingRename).where(PendingRename.status == "pending")
        if profile is not None:
            stmt = stmt.where(PendingRename.profile == profile)
        stmt = stmt.order_by(PendingRename.created_at).limit(limit)
        async with self._session_factory() as session:
            rows = await session.scalars(stmt)
            return list(rows)

    async def mark_status(
        self,
        task_id: str,
        status: str,
        *,
        file_id: str | None = None,
        new_name: str | None = None,
        error: str | None = None,
    ) -> None:
        """更新待重命名记录状态."""
        async with self._session_factory() as session:
            row = await session.get(PendingRename, task_id)
            if row is None:
                return
            row.status = status
            if file_id is not None:
                row.file_id = file_id
            if new_name is not None:
                row.new_name = new_name
            row.error = error
            row.updated_at = utcnow()
            await session.commit()
