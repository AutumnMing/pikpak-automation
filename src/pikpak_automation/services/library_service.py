"""资源库入库服务: 按 /<平台>/<作者> 目录归档云下载任务, 并可基于本地索引跳过重复链接."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from typing import Any

from ..adapters.pikpak.client import PikPakClient
from ..storage.catalog_repository import CatalogRepository, normalize_source_url
from .cloud_task_service import CloudTaskService
from .file_service import FileService

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class AddOutcome:
    """单条链接的入库结果. status: added / skipped / failed."""

    url: str
    status: str
    folder: str | None = None
    folder_id: str | None = None
    task_id: str | None = None
    file_name: str | None = None
    existing: list[str] = field(default_factory=list)
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def join_target(root: str | None, author: str | None) -> str | None:
    """拼接 /<root>/<author> 目标路径; 二者皆空返回 None(下载到根目录)."""
    segments = [seg for seg in ((root or "").strip("/"), (author or "").strip("/")) if seg]
    if not segments:
        return None
    return "/" + "/".join(segments)


_URL_PREFIXES = ("http://", "https://", "magnet:")


def parse_import_lines(
    text: str,
    *,
    root: str | None = None,
    default_author: str | None = None,
) -> list[tuple[str, str | None]]:
    """解析批量导入清单: 每行 `链接[<空白>作者]`, 支持 # 注释与空行.

    返回 (url, 目标目录) 列表; 目标目录 = /<root>/<作者>, 无作者时用 default_author.
    """
    items: list[tuple[str, str | None]] = []
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip().lstrip("\ufeff").strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t", 1) if "\t" in line else line.split(None, 1)
        url = parts[0].strip()
        if not url.lower().startswith(_URL_PREFIXES):
            raise ValueError(f"第 {number} 行不是有效链接（需 http/https/magnet）：{url[:60]}")
        author = parts[1].strip() if len(parts) > 1 else ""
        author = author.replace("/", "_").replace("\\", "_").strip() or (default_author or "")
        items.append((url, join_target(root, author)))
    return items


class LibraryService:
    """云下载入库: 自动创建目标目录 + 本地索引查重."""

    def __init__(
        self,
        client: PikPakClient,
        repo: CatalogRepository | None = None,
        *,
        profile: str = "default",
    ) -> None:
        self._files = FileService(client)
        self._tasks = CloudTaskService(client)
        self._repo = repo
        self._profile = profile
        self._folder_ids: dict[str, str] = {}

    async def add(
        self,
        url: str,
        *,
        to: str | None = None,
        skip_existing: bool = False,
        video_id: str | None = None,
    ) -> AddOutcome:
        """添加一条云下载任务; 目标目录不存在会自动创建. 失败时抛出异常."""
        url = url.strip()
        if not url:
            raise ValueError("链接不能为空")
        if skip_existing:
            if self._repo is None:
                raise ValueError("skip_existing 需要本地索引库")
            hits = await self._repo.find_by_source_url(url, profile=self._profile)
            if not hits and video_id:
                hits = await self._repo.find_by_video_id(video_id, profile=self._profile)
            if hits:
                return AddOutcome(url=url, status="skipped", existing=[h.path for h in hits])

        folder_id = await self._ensure_folder(to) if to else ""
        result = await asyncio.to_thread(self._tasks.add, url, parent_id=folder_id)
        return AddOutcome(
            url=url,
            status="added",
            folder=to,
            folder_id=folder_id or None,
            task_id=str(result.get("task_id") or "") or None,
            file_name=result.get("file_name"),
        )

    async def add_many(
        self,
        items: list[tuple[str, str | None]],
        *,
        skip_existing: bool = True,
        max_added: int | None = None,
        video_ids: dict[str, str] | None = None,
        on_progress: Callable[[int, int], Awaitable[None]] | None = None,
        cancel_check: Callable[[], Awaitable[bool]] | None = None,
    ) -> list[AddOutcome]:
        """批量入库, 单条失败不影响其余; 同一目录只解析/创建一次."""
        if max_added is not None and max_added < 1:
            raise ValueError(f"max_added 必须大于等于 1，当前为 {max_added}")
        outcomes: list[AddOutcome] = []
        seen: set[str] = set()
        added_count = 0
        total = len(items)
        for index, (url, to) in enumerate(items):
            if max_added is not None and added_count >= max_added:
                break
            if cancel_check is not None and await cancel_check():
                break
            if on_progress is not None:
                await on_progress(index, total)
            key = url.strip()
            norm_key = normalize_source_url(key)
            if norm_key in seen:
                outcomes.append(AddOutcome(url=key, status="skipped", existing=["(本批次重复)"]))
                continue
            seen.add(norm_key)
            vid = None
            if video_ids is not None:
                vid = video_ids.get(norm_key) or video_ids.get(key)
            try:
                outcome = await self.add(
                    url,
                    to=to,
                    skip_existing=skip_existing,
                    video_id=vid,
                )
                outcomes.append(outcome)
                if outcome.status == "added":
                    added_count += 1
            except Exception as exc:
                logger.warning("入库失败: %s: %s", url, exc)
                outcomes.append(AddOutcome(url=key, status="failed", folder=to, error=str(exc)))
        return outcomes

    async def _ensure_folder(self, path: str) -> str:
        if path not in self._folder_ids:
            self._folder_ids[path] = await asyncio.to_thread(self._files.ensure_folder_path, path)
        return self._folder_ids[path]
