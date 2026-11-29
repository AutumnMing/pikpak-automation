"""PikPak 文件操作服务."""

from __future__ import annotations

import fnmatch
import logging
import re
from collections import deque
from collections.abc import Iterator, Sequence
from typing import Any, Literal

from pydantic import BaseModel, Field

from ..adapters.pikpak.client import PikPakClient
from ..adapters.pikpak.models import FilePage, PikPakFile, RestoreResult

logger = logging.getLogger(__name__)

FileKind = Literal["file", "folder"]
UrlType = Literal["download", "play", "all"]

_SIZE_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([KMGTP]?i?B)?\s*$", re.IGNORECASE)
_SIZE_UNITS: dict[str, int] = {
    "": 1,
    "B": 1,
    "KB": 1000,
    "MB": 1000**2,
    "GB": 1000**3,
    "TB": 1000**4,
    "PB": 1000**5,
    "KIB": 1024,
    "MIB": 1024**2,
    "GIB": 1024**3,
    "TIB": 1024**4,
    "PIB": 1024**5,
}


class SearchHit(BaseModel):
    """文件搜索命中结果."""

    path: str
    file: PikPakFile


class TreeNode(BaseModel):
    """云端目录树节点."""

    file: PikPakFile
    children: list[TreeNode] = Field(default_factory=list)


class DiskUsage(BaseModel):
    """云端目录空间占用统计."""

    files: int = 0
    folders: int = 0
    total_bytes: int = 0


def parse_size_bytes(size: str | None) -> int:
    """将官方 CLI 返回的大小字符串解析为字节数, 无法解析时返回 0."""
    if not size or size == "-":
        return 0
    match = _SIZE_RE.match(size)
    if match is None:
        return 0
    value = float(match.group(1))
    unit = (match.group(2) or "").upper()
    factor = _SIZE_UNITS.get(unit)
    if factor is None:
        return 0
    return int(value * factor)


def format_bytes(total: int) -> str:
    """将字节数格式化为易读大小."""
    units = ("B", "KiB", "MiB", "GiB", "TiB")
    size = float(max(0, total))
    for unit in units[:-1]:
        if size < 1024.0:
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.2f} {unit}"
        size /= 1024.0
    return f"{size:.2f} {units[-1]}"


class FileService:
    """封装文件浏览, 目录操作, 路径解析与回收站操作."""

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

    def resolve_target(self, target: str, *, kind: FileKind | None = None) -> str:
        """把 / 开头的云端路径解析为资源 ID; 非 / 开头则原样视为 ID."""
        if not target:
            return ""
        if not target.startswith("/"):
            return target
        return self.resolve_path(target, kind=kind)

    def resolve_path(self, path: str, *, kind: FileKind | None = None) -> str:
        """把以 / 开头的云端路径逐级解析为目标 ID."""
        if not path.startswith("/"):
            raise ValueError(f"云端路径必须以 / 开头: {path}")
        parts = [segment for segment in path.strip("/").split("/") if segment]
        if not parts:
            if kind == "file":
                raise ValueError("根目录不是文件: /")
            return ""

        current_id = ""
        for index, segment in enumerate(parts):
            is_last = index == len(parts) - 1
            search_kind: FileKind | None = kind if is_last else "folder"
            matches = [
                item
                for item in self.iter_files(current_id, kind=search_kind)
                if item.name == segment
            ]
            if not matches:
                raise ValueError(f"云端路径不存在: {path}（未找到 {segment!r}）")
            if len(matches) > 1:
                candidates = ", ".join(f"{item.name}({item.id})" for item in matches[:5])
                raise ValueError(
                    f"云端路径存在同名冲突: {path}（{segment!r} 匹配多个 ID: {candidates}）"
                )
            current_id = matches[0].id
        return current_id

    def ensure_folder_path(self, path: str) -> str:
        """确保以 / 开头的云端目录路径存在, 缺失时逐级创建并返回末级目录 ID."""
        if not path.startswith("/"):
            raise ValueError(f"--parents 仅支持以 / 开头的云端路径: {path}")
        parts = [segment for segment in path.strip("/").split("/") if segment]
        current_id = ""
        for segment in parts:
            matches = [
                item for item in self.iter_files(current_id, kind="folder") if item.name == segment
            ]
            if len(matches) > 1:
                candidates = ", ".join(f"{item.name}({item.id})" for item in matches[:5])
                raise ValueError(
                    f"云端路径存在同名目录冲突: {path}（{segment!r} 匹配多个 ID: {candidates}）"
                )
            if len(matches) == 1:
                current_id = matches[0].id
                continue

            created = self.create_folder(segment, parent_id=current_id)
            created_id = _extract_created_id(created)
            if created_id:
                current_id = created_id
                continue
            refreshed = [
                item for item in self.iter_files(current_id, kind="folder") if item.name == segment
            ]
            if not refreshed:
                raise ValueError(f"创建目录后未能定位 ID: {segment}")
            current_id = refreshed[0].id
        return current_id

    def find(
        self,
        query: str,
        *,
        parent_id: str = "",
        base_path: str = "/",
        kind: FileKind | None = None,
        max_depth: int | None = None,
    ) -> list[SearchHit]:
        """按关键字或通配符递归搜索云端文件与目录."""
        pattern = query.strip()
        if not pattern:
            raise ValueError("搜索关键词不能为空")
        if max_depth is not None and max_depth < 0:
            raise ValueError("max_depth 不能小于 0")

        prefix = "/" if base_path == "/" else "/" + base_path.strip("/")
        has_wildcard = any(ch in pattern for ch in "*?[]")
        lowered = pattern.lower()

        def matches(name: str) -> bool:
            if has_wildcard:
                return fnmatch.fnmatchcase(name.lower(), lowered)
            return lowered in name.lower()

        hits: list[SearchHit] = []
        queue: deque[tuple[str, str, int]] = deque([(parent_id, prefix, 0)])
        while queue:
            folder_id, folder_path, depth = queue.popleft()
            for item in self.iter_files(folder_id):
                item_path = f"{folder_path.rstrip('/')}/{item.name}"
                if (kind is None or item.kind == kind) and matches(item.name):
                    hits.append(SearchHit(path=item_path, file=item))
                if item.kind == "folder" and (max_depth is None or depth < max_depth):
                    queue.append((item.id, item_path, depth + 1))
        return hits

    def resolve_glob(self, pattern: str, *, kind: FileKind | None = None) -> list[str]:
        """展开包含通配符的 /路径 为匹配的云端 ID 列表."""
        if not pattern.startswith("/") or not any(ch in pattern for ch in "*?[]"):
            return [self.resolve_target(pattern, kind=kind)]
        stripped = pattern.rstrip("/")
        if "/" not in stripped[1:]:
            parent_path = "/"
            name_pattern = stripped[1:]
        else:
            parent_path, name_pattern = stripped.rsplit("/", 1)
            if not parent_path:
                parent_path = "/"
        parent_id = self.resolve_path(parent_path, kind="folder")
        lowered = name_pattern.lower()
        matches = [
            item.id
            for item in self.iter_files(parent_id, kind=kind)
            if fnmatch.fnmatchcase(item.name.lower(), lowered)
        ]
        if not matches:
            raise ValueError(f"未找到匹配云端路径的文件: {pattern}")
        return matches

    def tree(self, parent_id: str = "", *, max_depth: int = 2) -> list[TreeNode]:
        """构建云端目录树."""
        if max_depth < 0:
            raise ValueError("max_depth 不能小于 0")
        return self._build_tree(parent_id, depth=0, max_depth=max_depth)

    def _build_tree(self, parent_id: str, *, depth: int, max_depth: int) -> list[TreeNode]:
        nodes: list[TreeNode] = []
        for item in self.iter_files(parent_id):
            children: list[TreeNode] = []
            if item.kind == "folder" and depth < max_depth:
                children = self._build_tree(item.id, depth=depth + 1, max_depth=max_depth)
            nodes.append(TreeNode(file=item, children=children))
        return nodes

    def du(self, parent_id: str = "") -> DiskUsage:
        """递归统计指定目录下的文件数、目录数与总字节数."""
        files = 0
        folders = 0
        total_bytes = 0
        queue: deque[str] = deque([parent_id])
        while queue:
            current = queue.popleft()
            for item in self.iter_files(current):
                if item.kind == "folder":
                    folders += 1
                    queue.append(item.id)
                else:
                    files += 1
                    total_bytes += parse_size_bytes(item.size)
        return DiskUsage(files=files, folders=folders, total_bytes=total_bytes)

    def get_file(
        self,
        file_id: str,
        *,
        url_type: UrlType | None = None,
        raw: bool = False,
    ) -> PikPakFile:
        """获取文件详情。"""
        return self._client.get_file(file_id, url_type=url_type, raw=raw)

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


def _extract_created_id(payload: dict[str, Any]) -> str | None:
    if isinstance(payload.get("id"), str) and payload["id"]:
        return str(payload["id"])
    nested = payload.get("file")
    if isinstance(nested, dict) and isinstance(nested.get("id"), str) and nested["id"]:
        return str(nested["id"])
    return None
