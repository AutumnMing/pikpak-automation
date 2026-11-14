"""PikPak 文件操作服务."""

from __future__ import annotations

import logging
from collections.abc import Iterator, Sequence
from typing import Any, Literal

from ..adapters.pikpak.client import PikPakClient
from ..adapters.pikpak.models import FilePage, PikPakFile, RestoreResult

logger = logging.getLogger(__name__)

FileKind = Literal["file", "folder"]
UrlType = Literal["download", "play", "all"]


class FileService:
    """封装文件浏览, 目录操作与回收站操作."""

    def __init__(self, client: PikPakClient) -> None:
        self._client = client

    def list_files(
        self,
        parent_id: str = "",
        *,
        limit: int = 100,
        token: str | None = None,
        kind: FileKind | None = None,
    ) -> FilePage:
        """列出目录内容."""
        return self._client.list_files(parent_id, limit=limit, token=token, kind=kind)

    def iter_files(
        self,
        parent_id: str = "",
        *,
        kind: FileKind | None = None,
        page_size: int = 100,
    ) -> Iterator[PikPakFile]:
        """自动翻页遍历目录下的文件."""
        token: str | None = None
        while True:
            page = self._client.list_files(
                parent_id,
                limit=page_size,
                token=token,
                kind=kind,
            )
            yield from page.files
            if not page.next_page_token:
                return
            token = page.next_page_token

    def get_file(
        self,
        file_id: str,
        *,
        url_type: UrlType | None = None,
    ) -> PikPakFile:
        """获取文件详情."""
        return self._client.get_file(file_id, url_type=url_type)

    def create_folder(self, name: str, *, parent_id: str = "") -> dict[str, Any]:
        """创建文件夹."""
        logger.debug("创建文件夹: %s", name)
        return self._client.create_folder(name, parent_id=parent_id)

    def move(
        self,
        file_ids: str | Sequence[str],
        target_folder_id: str = "",
    ) -> dict[str, Any]:
        """移动文件或文件夹."""
        logger.debug("移动文件: %s -> %s", file_ids, target_folder_id)
        return self._client.move(file_ids, target_folder_id)

    def copy(
        self,
        file_ids: str | Sequence[str],
        target_folder_id: str = "",
    ) -> dict[str, Any]:
        """复制文件或文件夹."""
        logger.debug("复制文件: %s -> %s", file_ids, target_folder_id)
        return self._client.copy(file_ids, target_folder_id)

    def rename(self, file_id: str, new_name: str) -> dict[str, Any]:
        """重命名文件或文件夹."""
        logger.debug("重命名文件: %s -> %s", file_id, new_name)
        return self._client.rename(file_id, new_name)

    def delete(self, file_ids: str | Sequence[str]) -> dict[str, Any]:
        """把文件或文件夹移入回收站."""
        logger.debug("删除文件: %s", file_ids)
        return self._client.delete(file_ids)

    def star(self, file_id: str) -> dict[str, Any]:
        """收藏文件."""
        return self._client.star(file_id)

    def unstar(self, file_id: str) -> dict[str, Any]:
        """取消收藏."""
        return self._client.unstar(file_id)

    def list_trash(self, *, limit: int = 100, token: str | None = None) -> FilePage:
        """列出回收站内容."""
        return self._client.list_trash(limit=limit, token=token)

    def restore_trash(self, file_ids: str | Sequence[str]) -> RestoreResult:
        """从回收站恢复文件或文件夹."""
        logger.debug("恢复回收站文件: %s", file_ids)
        return self._client.restore_trash(file_ids)
