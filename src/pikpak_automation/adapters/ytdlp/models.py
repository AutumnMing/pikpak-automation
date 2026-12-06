"""yt-dlp 适配层数据模型与异常定义."""

from __future__ import annotations

from dataclasses import dataclass, field


class YtDlpError(RuntimeError):
    """yt-dlp 适配层错误基类."""


class YtDlpNotFoundError(YtDlpError):
    """未找到 yt-dlp 可执行文件."""


class YtDlpTimeoutError(YtDlpError):
    """yt-dlp 命令执行超时."""


@dataclass(frozen=True, slots=True)
class YtDlpEntry:
    """yt-dlp 列表解析输出的单条视频条目."""

    platform: str
    video_id: str
    title: str
    webpage_url: str


@dataclass(frozen=True, slots=True)
class YtDlpVideoDetail:
    """yt-dlp 单视频详情解析结果（用于元数据入库与热度快照）."""

    platform: str
    video_id: str
    title: str
    webpage_url: str
    uploader: str = ""
    upload_date: str | None = None
    upload_timestamp: int | None = None
    duration: int = 0
    view_count: int = 0
    like_count: int = 0
    comment_count: int = 0
    tags: list[str] = field(default_factory=list)
    categories: list[str] = field(default_factory=list)
    thumbnail: str | None = None
