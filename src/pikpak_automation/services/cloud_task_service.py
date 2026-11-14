"""PikPak 云下载任务服务."""

from __future__ import annotations

import logging
from collections.abc import Iterator, Sequence
from typing import Any

from ..adapters.pikpak.client import PikPakClient
from ..adapters.pikpak.executor import CommandStream
from ..adapters.pikpak.models import PikPakTask, TaskPage

logger = logging.getLogger(__name__)


class CloudTaskService:
    """封装磁力与 HTTP 链接的云下载任务管理."""

    def __init__(self, client: PikPakClient) -> None:
        self._client = client

    def add(self, url: str, *, parent_id: str = "") -> dict[str, Any]:
        """添加云下载任务."""
        logger.debug("添加云下载任务: %s", url)
        return self._client.add_cloud_task(url, parent_id=parent_id)

    def list_tasks(
        self,
        *,
        status: str | None = None,
        limit: int = 20,
        token: str | None = None,
        task_type: str = "offline",
    ) -> TaskPage:
        """列出云下载任务."""
        return self._client.list_tasks(
            status=status,
            limit=limit,
            token=token,
            task_type=task_type,
        )

    def iter_tasks(
        self,
        *,
        status: str | None = None,
        task_type: str = "offline",
        page_size: int = 20,
    ) -> Iterator[PikPakTask]:
        """自动翻页遍历云下载任务."""
        token: str | None = None
        while True:
            page = self._client.list_tasks(
                status=status,
                limit=page_size,
                token=token,
                task_type=task_type,
            )
            yield from page.tasks
            if not page.next_page_token:
                return
            token = page.next_page_token

    def get(self, task_id: str) -> PikPakTask:
        """获取任务详情."""
        return self._client.get_task(task_id)

    def delete(
        self,
        task_ids: str | Sequence[str],
        *,
        delete_files: bool = False,
    ) -> dict[str, Any]:
        """删除任务, 可选同时删除关联文件."""
        logger.debug("删除云下载任务: %s", task_ids)
        return self._client.delete_tasks(task_ids, delete_files=delete_files)

    def watch(self, task_id: str) -> CommandStream:
        """实时监控任务状态."""
        return self._client.watch_task(task_id)
