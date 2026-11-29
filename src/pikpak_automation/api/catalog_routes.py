"""本地索引库（Catalog）相关的 HTTP 路由."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status

from ..services.catalog_service import CatalogService
from ..storage.catalog_repository import CatalogRecord, CatalogRepository
from .dependencies import get_catalog_repository, require_api_key

router = APIRouter(
    prefix="/api/v1/catalog",
    tags=["catalog"],
    dependencies=[Depends(require_api_key)],
)

CatalogRepoDep = Annotated[CatalogRepository, Depends(get_catalog_repository)]


@router.get("/search")
async def search_catalog(
    repo: CatalogRepoDep,
    q: Annotated[str, Query(min_length=1, description="名称、路径或来源链接关键字")],
    profile: Annotated[str, Query()] = "default",
    kind: Annotated[Literal["file", "folder"] | None, Query()] = None,
    source_type: Annotated[Literal["url", "magnet", "share", "upload"] | None, Query()] = None,
    include_trashed: Annotated[bool, Query()] = False,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
) -> list[dict[str, Any]]:
    """在本地索引库中搜索文件或来源链接."""
    items = await CatalogService(repo).search(
        q,
        profile=profile,
        kind=kind,
        source_type=source_type,
        include_trashed=include_trashed,
        limit=limit,
    )
    return [_record_to_dict(item) for item in items]


@router.get("/tree")
async def tree_catalog(
    repo: CatalogRepoDep,
    target: Annotated[str, Query()] = "",
    profile: Annotated[str, Query()] = "default",
    depth: Annotated[int | None, Query(ge=0)] = None,
    include_trashed: Annotated[bool, Query()] = False,
) -> list[dict[str, Any]]:
    """从本地索引库导出轻量嵌套树形结构."""
    try:
        nodes = await CatalogService(repo).tree(
            target,
            profile=profile,
            max_depth=depth,
            include_trashed=include_trashed,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return [node.model_dump(mode="json") for node in nodes]


@router.get("/check-url")
async def check_url_catalog(
    repo: CatalogRepoDep,
    url: Annotated[str, Query(min_length=1)],
    profile: Annotated[str, Query()] = "default",
    include_trashed: Annotated[bool, Query()] = False,
) -> dict[str, Any]:
    """检查指定来源链接是否已存在于本地索引库."""
    matches = await CatalogService(repo).check_url(
        url,
        profile=profile,
        include_trashed=include_trashed,
    )
    return {
        "exists": bool(matches),
        "matches": [_record_to_dict(item) for item in matches],
    }


@router.get("/dupes")
async def dupes_catalog(
    repo: CatalogRepoDep,
    by: Annotated[Literal["hash", "source_url"], Query()] = "hash",
    profile: Annotated[str, Query()] = "default",
) -> dict[str, list[dict[str, Any]]]:
    """查找本地索引库中存在重复的文件组."""
    groups = await CatalogService(repo).find_duplicates(by=by, profile=profile)
    return {key: [_record_to_dict(item) for item in items] for key, items in groups.items()}


@router.get("/stats")
async def stats_catalog(
    repo: CatalogRepoDep,
    profile: Annotated[str, Query()] = "default",
) -> dict[str, Any]:
    """获取本地索引库统计概况."""
    stats = await CatalogService(repo).get_stats(profile=profile)
    last_sync = (
        {
            "id": stats.last_sync.id,
            "root_path": stats.last_sync.root_path,
            "scanned_files": stats.last_sync.scanned_files,
            "scanned_folders": stats.last_sync.scanned_folders,
            "marked_trashed": stats.last_sync.marked_trashed,
            "finished_at": (
                stats.last_sync.finished_at.isoformat() if stats.last_sync.finished_at else None
            ),
        }
        if stats.last_sync is not None
        else None
    )
    return {
        "profile": stats.profile,
        "files": stats.files,
        "folders": stats.folders,
        "trashed": stats.trashed,
        "total_bytes": stats.total_bytes,
        "by_source_type": stats.by_source_type,
        "last_sync": last_sync,
    }


@router.get("/files/{file_id}")
async def get_catalog_file(
    file_id: str,
    repo: CatalogRepoDep,
    profile: Annotated[str, Query()] = "default",
    raw: Annotated[bool, Query()] = False,
) -> dict[str, Any]:
    """按文件 ID 从本地索引库获取明细."""
    item = await CatalogService(repo).get_entry(file_id, profile=profile)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="文件不存在")
    return _record_to_dict(item, include_raw=raw)


def _record_to_dict(item: CatalogRecord, *, include_raw: bool = False) -> dict[str, Any]:
    data: dict[str, Any] = {
        "profile": item.profile,
        "id": item.id,
        "parent_id": item.parent_id,
        "path": item.path,
        "name": item.name,
        "kind": item.kind,
        "size_bytes": item.size_bytes,
        "hash": item.hash,
        "source_type": item.source_type,
        "source_platform": item.source_platform,
        "source_url": item.source_url,
        "original_share_id": item.original_share_id,
        "duration_sec": item.duration_sec,
        "width": item.width,
        "height": item.height,
        "trashed": item.trashed,
        "cloud_created_at": item.cloud_created_at.isoformat() if item.cloud_created_at else None,
        "cloud_modified_at": (
            item.cloud_modified_at.isoformat() if item.cloud_modified_at else None
        ),
        "last_seen_at": item.last_seen_at.isoformat() if item.last_seen_at else None,
    }
    if include_raw:
        data["raw_data"] = item.raw_data
    return data
