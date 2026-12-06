"""SQLAlchemy 持久化模型."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    """返回当前 UTC 时间."""
    return datetime.now(UTC)


class Base(DeclarativeBase):
    """ORM 基类."""


class Job(Base):
    """本地异步任务."""

    __tablename__ = "jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    kind: Mapped[str] = mapped_column(String(50), index=True)
    status: Mapped[str] = mapped_column(String(20), index=True, default="pending")
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    message: Mapped[str | None] = mapped_column(Text, nullable=True)
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    next_run_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
    )
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


class Schedule(Base):
    """Cron 定时任务配置."""

    __tablename__ = "schedules"

    id: Mapped[str] = mapped_column(String(100), primary_key=True)
    kind: Mapped[str] = mapped_column(String(50))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    cron: Mapped[str] = mapped_column(String(100))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
    )


class Creator(Base):
    """yt-dlp 创作者订阅追踪表."""

    __tablename__ = "creators"
    __table_args__ = (UniqueConstraint("site", "creator_uid", name="uq_creators_site_uid"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    site: Mapped[str] = mapped_column(String(64), index=True)
    creator_uid: Mapped[str] = mapped_column(String(128))
    homepage_url: Mapped[str] = mapped_column(String(512))
    root: Mapped[str | None] = mapped_column(String(128), nullable=True)
    profile: Mapped[str | None] = mapped_column(String(64), nullable=True)
    fetch_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    last_synced_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
    )


class Video(Base):
    """全平台视频静态元数据表（二期追踪）."""

    __tablename__ = "videos"
    __table_args__ = (Index("ix_videos_creator_date", "creator_id", "upload_date"),)

    platform: Mapped[str] = mapped_column(String(32), primary_key=True)
    video_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    creator_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("creators.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    title: Mapped[str] = mapped_column(Text, default="")
    webpage_url: Mapped[str] = mapped_column(String(512), index=True)
    upload_date: Mapped[str | None] = mapped_column(String(16), nullable=True, index=True)
    duration: Mapped[int] = mapped_column(Integer, default=0)
    tags: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    thumbnail: Mapped[str | None] = mapped_column(String(512), nullable=True)
    extra_data: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
    )
    last_scraped_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


class VideoMetric(Base):
    """全平台视频时间序列指标快照表（追加写入）."""

    __tablename__ = "video_metrics"
    __table_args__ = (
        ForeignKeyConstraint(
            ["platform", "video_id"],
            ["videos.platform", "videos.video_id"],
            ondelete="CASCADE",
        ),
        Index("ix_video_metrics_vid_time", "platform", "video_id", "scraped_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    platform: Mapped[str] = mapped_column(String(32))
    video_id: Mapped[str] = mapped_column(String(128))
    scraped_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
    )
    view_count: Mapped[int] = mapped_column(BigInteger, default=0)
    like_count: Mapped[int] = mapped_column(Integer, default=0)
    comment_count: Mapped[int] = mapped_column(Integer, default=0)


class CloudFile(Base):
    """云端文件与目录本地索引."""

    __tablename__ = "cloud_files"
    __table_args__ = (
        Index("ix_cloud_files_profile_parent_trashed", "profile", "parent_id", "trashed"),
    )

    profile: Mapped[str] = mapped_column(String(64), primary_key=True, default="default")
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    parent_id: Mapped[str] = mapped_column(String(64), index=True, default="")
    path: Mapped[str] = mapped_column(Text, index=True)
    name: Mapped[str] = mapped_column(String(512), index=True)
    kind: Mapped[str] = mapped_column(String(16), index=True)
    size_bytes: Mapped[int] = mapped_column(BigInteger, index=True, default=0)
    mime_type: Mapped[str | None] = mapped_column(String(128), nullable=True)
    hash: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True, index=True)
    source_task_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    duration_sec: Mapped[int | None] = mapped_column(Integer, nullable=True)
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    starred: Mapped[bool] = mapped_column(Boolean, default=False)
    trashed: Mapped[bool] = mapped_column(Boolean, index=True, default=False)
    cloud_created_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    cloud_modified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    raw_data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        index=True,
        default=utcnow,
    )


class CloudNode(Base):
    """云端文件与目录树窄表（高频遍历与目录树组装）."""

    __tablename__ = "cloud_nodes"
    __table_args__ = (
        Index("ix_cloud_nodes_profile_parent_trashed", "profile", "parent_id", "trashed"),
        Index("ix_cloud_nodes_profile_path", "profile", "path"),
    )

    profile: Mapped[str] = mapped_column(String(64), primary_key=True, default="default")
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    parent_id: Mapped[str] = mapped_column(String(64), index=True, default="")
    path: Mapped[str] = mapped_column(Text, index=True)
    name: Mapped[str] = mapped_column(String(512), index=True)
    kind: Mapped[str] = mapped_column(String(16), index=True)
    size_bytes: Mapped[int] = mapped_column(BigInteger, index=True, default=0)
    trashed: Mapped[bool] = mapped_column(Boolean, index=True, default=False)
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        index=True,
        default=utcnow,
    )


class CloudFileDetail(Base):
    """云端文件与目录明细宽表（来源、媒体属性与原始 JSON）."""

    __tablename__ = "cloud_file_details"
    __table_args__ = (
        ForeignKeyConstraint(
            ["profile", "id"],
            ["cloud_nodes.profile", "cloud_nodes.id"],
            ondelete="CASCADE",
        ),
    )

    profile: Mapped[str] = mapped_column(String(64), primary_key=True, default="default")
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    mime_type: Mapped[str | None] = mapped_column(String(128), nullable=True)
    hash: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    source_type: Mapped[str] = mapped_column(String(20), index=True, default="upload")
    source_platform: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True, index=True)
    original_share_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    source_task_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    duration_sec: Mapped[int | None] = mapped_column(Integer, nullable=True)
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    starred: Mapped[bool] = mapped_column(Boolean, default=False)
    cloud_created_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    cloud_modified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    raw_data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    detail_synced_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
    )


class SyncRun(Base):
    """云端索引同步执行记录."""

    __tablename__ = "sync_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    profile: Mapped[str] = mapped_column(String(64), index=True, default="default")
    root_path: Mapped[str] = mapped_column(Text, default="/")
    status: Mapped[str] = mapped_column(String(20), index=True, default="running")
    scanned_files: Mapped[int] = mapped_column(Integer, default=0)
    scanned_folders: Mapped[int] = mapped_column(Integer, default=0)
    marked_trashed: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


class PendingRename(Base):
    """离线下载任务完成后的待重命名记录."""

    __tablename__ = "pending_renames"
    __table_args__ = (
        Index("ix_pending_renames_status_profile", "status", "profile"),
    )

    task_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    profile: Mapped[str] = mapped_column(String(64), default="default", index=True)
    platform: Mapped[str] = mapped_column(String(32), default="")
    video_id: Mapped[str] = mapped_column(String(128), index=True)
    target_stem: Mapped[str] = mapped_column(String(256))
    folder_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    file_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    new_name: Mapped[str | None] = mapped_column(String(512), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
    )
