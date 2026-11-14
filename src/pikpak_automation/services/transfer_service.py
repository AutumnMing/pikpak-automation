"""PikPak 上传下载服务."""

from __future__ import annotations

import logging
import os
from collections.abc import Sequence
from pathlib import Path

from ..adapters.pikpak.client import PikPakClient
from ..adapters.pikpak.models import UploadResult

logger = logging.getLogger(__name__)


class TransferService:
    """封装上传, 下载与链接获取."""

    def __init__(self, client: PikPakClient) -> None:
        self._client = client

    def upload(
        self,
        path: str | os.PathLike[str],
        *,
        parent_id: str = "",
        name: str | None = None,
        wait: bool = False,
        parallel: int = 3,
        part_size: str | None = None,
        timeout: float | None = None,
    ) -> UploadResult:
        """上传本地文件或目录."""
        logger.info("开始上传: %s", path)
        result = self._client.upload(
            path,
            parent_id=parent_id,
            name=name,
            wait=wait,
            parallel=parallel,
            part_size=part_size,
            timeout=timeout,
        )
        logger.info("上传完成: %s", result.name or path)
        return result

    def download(
        self,
        file_ids: str | Sequence[str],
        *,
        output: str | os.PathLike[str] | None = None,
        parallel: int = 8,
        timeout: float | None = None,
    ) -> list[Path]:
        """下载文件到本地."""
        logger.info("开始下载: %s", file_ids)
        paths = self._client.download(
            file_ids,
            output=output,
            parallel=parallel,
            timeout=timeout,
        )
        logger.info("下载完成: %s", paths)
        return paths

    def download_urls(
        self,
        file_ids: str | Sequence[str],
        *,
        timeout: float | None = None,
    ) -> list[str]:
        """获取下载直链, 不下载文件."""
        return self._client.download_urls(file_ids, timeout=timeout)

    def play_url(self, file_id: str) -> str:
        """获取流媒体播放地址."""
        return self._client.play_url(file_id)
