"""PikPak 分享管理服务."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

from ..adapters.pikpak.client import PikPakClient
from ..adapters.pikpak.models import (
    RestoreResult,
    ShareHistoryPage,
    ShareInfo,
    SharePage,
)

logger = logging.getLogger(__name__)


class ShareService:
    """封装分享创建, 查看, 保存与删除."""

    def __init__(self, client: PikPakClient) -> None:
        self._client = client

    def create(
        self,
        file_ids: str | Sequence[str],
        *,
        title: str | None = None,
        expiration: int = -1,
        password: str | None = None,
        random_password: bool = False,
        restore_limit: int = -1,
    ) -> ShareInfo:
        """创建分享链接."""
        logger.debug("创建分享: %s", file_ids)
        return self._client.create_share(
            file_ids,
            title=title,
            expiration=expiration,
            password=password,
            random_password=random_password,
            restore_limit=restore_limit,
        )

    def list_shares(self, *, limit: int = 20, token: str | None = None) -> SharePage:
        """列出我的分享."""
        return self._client.list_shares(limit=limit, token=token)

    def get(
        self,
        share_id: str,
        *,
        password: str | None = None,
        parent_id: str | None = None,
        limit: int = 100,
        token: str | None = None,
    ) -> ShareInfo:
        """查看分享详情."""
        return self._client.get_share(
            share_id,
            password=password,
            parent_id=parent_id,
            limit=limit,
            token=token,
        )

    def restore(
        self,
        share_id: str,
        *,
        password: str | None = None,
        parent_id: str | None = None,
        file_ids: str | Sequence[str] | None = None,
    ) -> RestoreResult:
        """把分享文件保存到自己的网盘."""
        logger.debug("保存分享: %s", share_id)
        return self._client.restore_share(
            share_id,
            password=password,
            parent_id=parent_id,
            file_ids=file_ids,
        )

    def delete(self, share_ids: str | Sequence[str]) -> dict[str, Any]:
        """删除分享."""
        logger.debug("删除分享: %s", share_ids)
        return self._client.delete_shares(share_ids)

    def history(self, *, limit: int = 20, token: str | None = None) -> ShareHistoryPage:
        """列出分享保存记录."""
        return self._client.share_history(limit=limit, token=token)
