"""日志配置."""

from __future__ import annotations

import logging
import sys
from types import FrameType

from loguru import logger

from .config import Settings


class InterceptHandler(logging.Handler):
    """把标准库 logging 转发到 loguru."""

    def emit(self, record: logging.LogRecord) -> None:
        level: str | int
        try:
            level = logger.level(record.levelname).name
        except ValueError:
            level = record.levelno

        frame: FrameType | None = logging.currentframe()
        depth = 2
        while frame is not None and frame.f_code.co_filename == logging.__file__:
            frame = frame.f_back
            depth += 1
        logger.opt(depth=depth, exception=record.exc_info).log(level, record.getMessage())


def configure_logging(settings: Settings) -> None:
    """配置控制台与文件日志."""
    logger.remove()
    level = settings.log_level.upper()
    logger.add(sys.stderr, level=level)

    log_dir = settings.effective_log_dir
    log_dir.mkdir(parents=True, exist_ok=True)
    logger.add(
        str(log_dir / "app.log"),
        level=level,
        rotation="10 MB",
        retention="7 days",
        encoding="utf-8",
    )
    logging.basicConfig(handlers=[InterceptHandler()], level=0, force=True)
