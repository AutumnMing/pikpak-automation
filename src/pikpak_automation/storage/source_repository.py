"""创作者订阅仓储, 封装 Creator 的增删改查."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import CursorResult, delete, desc, select, tuple_, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ..adapters.ytdlp.models import YtDlpVideoDetail
from .models import Creator, Video, VideoMetric, utcnow


@dataclass(frozen=True, slots=True)
class VideoStatRow:
    """视频最新热度指标与播放增量统计行."""

    platform: str
    video_id: str
    author: str | None
    title: str
    webpage_url: str
    upload_date: str | None
    duration: int
    view_count: int
    like_count: int
    comment_count: int
    view_delta: int | None
    scraped_at: datetime

    @property
    def like_rate_pct(self) -> float:
        """点赞率百分比."""
        if self.view_count <= 0:
            return 0.0
        return round(self.like_count / self.view_count * 100.0, 2)


def needs_detail_refresh(video: Video, *, now: datetime | None = None) -> bool:
    """按发布年龄衰减策略判断老视频是否需要刷新详情快照."""
    if video.last_scraped_at is None:
        return True
    current = now or utcnow()
    last_scraped = (
        video.last_scraped_at.replace(tzinfo=UTC)
        if video.last_scraped_at.tzinfo is None
        else video.last_scraped_at
    )
    elapsed = current - last_scraped

    if video.upload_date and len(video.upload_date) == 8 and video.upload_date.isdigit():
        try:
            published = datetime.strptime(video.upload_date, "%Y%m%d").replace(tzinfo=UTC)
            age_days = max(0, (current - published).days)
            if age_days <= 7:
                return elapsed >= timedelta(days=1)
            if age_days <= 30:
                return elapsed >= timedelta(days=7)
            return elapsed >= timedelta(days=30)
        except ValueError:
            pass
    return elapsed >= timedelta(days=7)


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

    async def get_videos_map(
        self,
        keys: Sequence[tuple[str, str]],
    ) -> dict[tuple[str, str], Video]:
        """按 (platform, video_id) 批量查询已有视频记录."""
        unique_keys = list(dict.fromkeys((p, vid) for p, vid in keys if p and vid))
        if not unique_keys:
            return {}
        stmt = select(Video).where(tuple_(Video.platform, Video.video_id).in_(unique_keys))
        async with self._session_factory() as session:
            rows = await session.scalars(stmt)
            return {(row.platform, row.video_id): row for row in rows}

    async def record_video_snapshot(
        self,
        detail: YtDlpVideoDetail,
        *,
        creator_id: int | None = None,
        scraped_at: datetime | None = None,
    ) -> None:
        """Upsert 视频静态元数据并追加写入一条时序指标快照."""
        ts = scraped_at or utcnow()
        extra_data: dict[str, Any] = {}
        if detail.categories:
            extra_data["categories"] = detail.categories
        if detail.uploader:
            extra_data["uploader"] = detail.uploader
        if detail.upload_timestamp is not None:
            extra_data["upload_timestamp"] = detail.upload_timestamp

        insert_stmt = sqlite_insert(Video).values(
            platform=detail.platform,
            video_id=detail.video_id,
            creator_id=creator_id,
            title=detail.title,
            webpage_url=detail.webpage_url,
            upload_date=detail.upload_date,
            duration=detail.duration,
            tags=detail.tags or None,
            thumbnail=detail.thumbnail,
            extra_data=extra_data or None,
            first_seen_at=ts,
            last_scraped_at=ts,
        )
        exc = insert_stmt.excluded
        upsert_stmt = insert_stmt.on_conflict_do_update(
            index_elements=[Video.platform, Video.video_id],
            set_={
                "creator_id": exc.creator_id if creator_id is not None else Video.creator_id,
                "title": exc.title,
                "webpage_url": exc.webpage_url,
                "upload_date": exc.upload_date,
                "duration": exc.duration,
                "tags": exc.tags,
                "thumbnail": exc.thumbnail,
                "extra_data": exc.extra_data,
                "last_scraped_at": exc.last_scraped_at,
            },
        )
        metric = VideoMetric(
            platform=detail.platform,
            video_id=detail.video_id,
            scraped_at=ts,
            view_count=detail.view_count,
            like_count=detail.like_count,
            comment_count=detail.comment_count,
        )
        async with self._session_factory() as session:
            await session.execute(upsert_stmt)
            session.add(metric)
            await session.commit()

    async def list_video_stats(
        self,
        *,
        platform: str | None = None,
        author: str | None = None,
        limit: int = 20,
    ) -> list[VideoStatRow]:
        """查询各视频最新热度快照及相对上一次快照的播放增量."""
        stmt = select(Video, Creator.creator_uid).outerjoin(Creator, Video.creator_id == Creator.id)
        if platform is not None:
            stmt = stmt.where(Video.platform == platform.lower())
        if author is not None:
            stmt = stmt.where(Creator.creator_uid == author)

        async with self._session_factory() as session:
            video_rows = (await session.execute(stmt)).all()
            if not video_rows:
                return []

            keys = [(v.platform, v.video_id) for v, _ in video_rows]
            metrics_stmt = (
                select(VideoMetric)
                .where(tuple_(VideoMetric.platform, VideoMetric.video_id).in_(keys))
                .order_by(
                    VideoMetric.platform,
                    VideoMetric.video_id,
                    desc(VideoMetric.scraped_at),
                    desc(VideoMetric.id),
                )
            )
            metric_rows = list(await session.scalars(metrics_stmt))

        by_key: dict[tuple[str, str], list[VideoMetric]] = {}
        for m in metric_rows:
            bucket = by_key.setdefault((m.platform, m.video_id), [])
            if len(bucket) < 2:
                bucket.append(m)

        stats: list[VideoStatRow] = []
        for video, creator_uid in video_rows:
            snaps = by_key.get((video.platform, video.video_id))
            if not snaps:
                continue
            latest = snaps[0]
            prev = snaps[1] if len(snaps) > 1 else None
            delta = (latest.view_count - prev.view_count) if prev is not None else None
            stats.append(
                VideoStatRow(
                    platform=video.platform,
                    video_id=video.video_id,
                    author=creator_uid,
                    title=video.title,
                    webpage_url=video.webpage_url,
                    upload_date=video.upload_date,
                    duration=video.duration,
                    view_count=latest.view_count,
                    like_count=latest.like_count,
                    comment_count=latest.comment_count,
                    view_delta=delta,
                    scraped_at=latest.scraped_at,
                )
            )

        stats.sort(key=lambda row: row.view_count, reverse=True)
        return stats[: max(1, limit)]
