"""解析官方 CLI 的进度条输出。

官方 CLI 使用 Go 的 progressbar 库, 进度行形如:

    12.34% [====>-----] 1.2 GiB/9.8 GiB 3.4 MiB/s ETA 2m10s

进度条默认写入 stderr, 并以回车符刷新; 这里只提取百分比与可读消息。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# 进度条百分比, 允许 0-100 与小数
_PERCENT_RE = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d+)?)\s*%")
# 阶段提示, 例如 "Downloading movie.mp4..."
_PHASE_RE = re.compile(r"(Downloading|Uploading|Processing)\s+(.+?)(?:\.{2,}|$)")
# ANSI / OSC 控制序列, 进度条与终端输出可能带颜色或标题控制符
_ANSI_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-9;?]*[A-Za-z]")


@dataclass(frozen=True, slots=True)
class ProgressUpdate:
    """一次进度更新, progress 范围为 0-1."""

    progress: float
    message: str | None = None


def parse_progress_line(text: str) -> ProgressUpdate | None:
    """从一行 CLI 输出中解析进度, 无法解析时返回 None."""
    cleaned = _ANSI_RE.sub("", text).strip()
    if not cleaned:
        return None

    phase = _PHASE_RE.search(cleaned)
    message = phase.group(2).strip() if phase else None

    match = _PERCENT_RE.search(cleaned)
    if match is None:
        # 没有百分比的阶段提示也值得上报, 进度保持未知
        return ProgressUpdate(progress=0.0, message=message) if message else None

    percent = float(match.group(1))
    if percent > 100:
        return None
    progress = max(0.0, min(1.0, percent / 100.0))
    return ProgressUpdate(progress=progress, message=message or cleaned)
