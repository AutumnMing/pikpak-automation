"""yt-dlp 适配层数据模型与异常定义."""

from __future__ import annotations

from dataclasses import dataclass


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
