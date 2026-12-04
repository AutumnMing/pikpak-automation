"""创作者订阅仓储, 封装 Creator 的增删改查."""

from __future__ import annotations

from datetime import datetime
from typing import Any, cast

from sqlalchemy import CursorResult, delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from .models import Creator, utcnow


class SourceRepository:
    """基于 SQLAlchemy AsyncSession 的创作者订阅仓储."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def upsert(
        self,
        *,
        site: str,
        creator_uid: str,
        homepage_url: str,
        root: str | None = None,
        profile: str | None = None,
        fetch_limit: int | None = None,
        enabled: bool = True,
    ) -> Creator:
        """新增或更新创作者订阅."""
        async with self._session_factory() as session:
            stmt = select(Creator).where(
                Creator.site == site,
                Creator.creator_uid == creator_uid,
            )
            existing = await session.scalar(stmt)
            if existing is not None:
                existing.homepage_url = homepage_url
                existing.root = root
                existing.profile = profile
                existing.fetch_limit = fetch_limit
                existing.enabled = enabled
                await session.commit()
                await session.refresh(existing)
                return existing

            creator = Creator(
                site=site,
                creator_uid=creator_uid,
                homepage_url=homepage_url,
                root=root,
                profile=profile,
                fetch_limit=fetch_limit,
                enabled=enabled,
            )
            session.add(creator)
            await session.commit()
            await session.refresh(creator)
            return creator

    async def get(self, creator_id: int) -> Creator | None:
        """按主键 ID 查询订阅."""
        async with self._session_factory() as session:
            return await session.get(Creator, creator_id)

    async def get_by_site_uid(self, site: str, creator_uid: str) -> Creator | None:
        """按站点与博主标识查询订阅."""
        stmt = select(Creator).where(
            Creator.site == site,
            Creator.creator_uid == creator_uid,
        )
        async with self._session_factory() as session:
            return await session.scalar(stmt)

    async def list_creators(
        self,
        *,
        site: str | None = None,
        enabled_only: bool = False,
    ) -> list[Creator]:
        """列出订阅博主, 按站点与博主名排序."""
        stmt = select(Creator)
        if site is not None:
            stmt = stmt.where(Creator.site == site)
        if enabled_only:
            stmt = stmt.where(Creator.enabled.is_(True))
        stmt = stmt.order_by(Creator.site, Creator.creator_uid)
        async with self._session_factory() as session:
            result = await session.scalars(stmt)
            return list(result)

    async def set_enabled(self, site: str, creator_uid: str, enabled: bool) -> bool:
        """启用或停用订阅, 未找到返回 False."""
        stmt = (
            update(Creator)
            .where(Creator.site == site, Creator.creator_uid == creator_uid)
            .values(enabled=enabled)
        )
        async with self._session_factory() as session:
            result = cast(CursorResult[Any], await session.execute(stmt))
            await session.commit()
            return (result.rowcount or 0) > 0

    async def delete(self, site: str, creator_uid: str) -> bool:
        """删除指定订阅, 未找到返回 False."""
        stmt = delete(Creator).where(
            Creator.site == site,
            Creator.creator_uid == creator_uid,
        )
        async with self._session_factory() as session:
            result = cast(CursorResult[Any], await session.execute(stmt))
            await session.commit()
            return (result.rowcount or 0) > 0

    async def mark_synced(self, creator_id: int, synced_at: datetime | None = None) -> None:
        """记录最近一次同步时间."""
        ts = synced_at or utcnow()
        stmt = update(Creator).where(Creator.id == creator_id).values(last_synced_at=ts)
        async with self._session_factory() as session:
            await session.execute(stmt)
            await session.commit()
