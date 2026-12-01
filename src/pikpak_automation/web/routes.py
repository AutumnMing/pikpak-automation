"""Web UI 页面与 HTMX 片段路由."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool

from ..core.config import Settings
from ..services import AuthService, CatalogService
from ..services.file_service import FileService
from ..storage.catalog_repository import CatalogRepository
from ..storage.models import Job
from ..storage.repository import JobRepository
from ..tasks import JobKind
from .dependencies import (
    get_auth_service,
    get_file_service,
    get_templates,
    get_web_catalog_repository,
    get_web_repository,
    get_web_settings,
)

router = APIRouter(include_in_schema=False)

TemplatesDep = Annotated[Jinja2Templates, Depends(get_templates)]
SettingsDep = Annotated[Settings, Depends(get_web_settings)]
FileServiceDep = Annotated[FileService, Depends(get_file_service)]
AuthServiceDep = Annotated[AuthService, Depends(get_auth_service)]
RepositoryDep = Annotated[JobRepository, Depends(get_web_repository)]
CatalogRepoDep = Annotated[CatalogRepository, Depends(get_web_catalog_repository)]

_LIBRARY_SORTS = ("size", "count", "name", "recent")


def _format_bytes(size: int | str | None) -> str:
    """将字节数格式化为易读单位."""
    if size is None or size == "":
        return "-"
    try:
        value = float(size)
    except (TypeError, ValueError):
        return "-"
    if value < 0:
        return "-"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024.0 or unit == "TB":
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.1f} {unit}"
        value /= 1024.0
    return "-"


def _toast_response(
    templates: Jinja2Templates,
    request: Request,
    message: str,
    *,
    is_error: bool = False,
) -> HTMLResponse:
    response = templates.TemplateResponse(
        request,
        "partials/toast.html",
        {"message": message, "is_error": is_error},
    )
    response.headers["HX-Retarget"] = "#toast"
    response.headers["HX-Reswap"] = "innerHTML"
    return response


def _build_breadcrumbs(
    service: FileService,
    folder_id: str,
) -> list[dict[str, str]]:
    """沿 parent_id 向上回溯构建面包屑 (最多 10 层防循环)."""
    crumbs: list[dict[str, str]] = []
    seen: set[str] = set()
    current = folder_id
    for _ in range(10):
        if not current or current in seen:
            break
        seen.add(current)
        try:
            info = service.get_file(current)
        except Exception:
            break
        crumbs.append({"id": info.id, "name": info.name})
        current = info.parent_id or ""
    crumbs.reverse()
    return crumbs


def _serialize_file_items(items: list[Any]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for item in items:
        kind_str = str(getattr(item, "kind", ""))
        is_folder = "folder" in kind_str.lower()
        modified = getattr(item, "modified", None) or getattr(item, "created", None) or ""
        result.append(
            {
                "id": item.id,
                "name": item.name,
                "is_folder": is_folder,
                "size_text": "-" if is_folder else _format_bytes(getattr(item, "size", None)),
                "modified_text": str(modified)[:19].replace("T", " ") if modified else "-",
            }
        )
    return result


def _load_folder_context(
    service: FileService,
    settings: Settings,
    *,
    folder_id: str = "",
    path: str = "",
) -> dict[str, Any]:
    resolved_id = folder_id
    if path and not resolved_id:
        resolved_id = service.resolve_path(path)
    page = service.list_files(parent_id=resolved_id)
    breadcrumbs = _build_breadcrumbs(service, resolved_id) if resolved_id else []
    return {
        "current_id": resolved_id,
        "breadcrumbs": breadcrumbs,
        "items": _serialize_file_items(page.files),
        "default_download_dir": str(settings.data_dir / "downloads"),
    }


@router.get("/", response_class=HTMLResponse)
async def files_page(
    request: Request,
    templates: TemplatesDep,
    settings: SettingsDep,
    service: FileServiceDep,
    id: str = Query(default=""),
    path: str = Query(default=""),
) -> HTMLResponse:
    """文件浏览整页."""
    auth_warning = ""
    try:
        ctx = await run_in_threadpool(
            _load_folder_context,
            service,
            settings,
            folder_id=id,
            path=path,
        )
    except Exception as exc:
        auth_warning = f"加载文件列表失败: {exc}"
        ctx = {
            "current_id": id,
            "breadcrumbs": [],
            "items": [],
            "default_download_dir": str(settings.data_dir / "downloads"),
        }

    return templates.TemplateResponse(
        request,
        "files.html",
        {
            "active_page": "files",
            "profile": settings.default_profile,
            "auth_warning": auth_warning,
            **ctx,
        },
    )


@router.get("/ui/files", response_class=HTMLResponse)
async def files_partial(
    request: Request,
    templates: TemplatesDep,
    settings: SettingsDep,
    service: FileServiceDep,
    id: str = Query(default=""),
) -> HTMLResponse:
    """文件表格局部片段."""
    try:
        ctx = await run_in_threadpool(_load_folder_context, service, settings, folder_id=id)
    except Exception as exc:
        return _toast_response(templates, request, f"加载目录失败: {exc}", is_error=True)

    return templates.TemplateResponse(request, "partials/file_table.html", ctx)


@router.post("/ui/folders", response_class=HTMLResponse)
async def create_folder_action(
    request: Request,
    templates: TemplatesDep,
    settings: SettingsDep,
    service: FileServiceDep,
    name: str = Form(...),
    parent_id: str = Form(default=""),
) -> HTMLResponse:
    """新建文件夹并刷新表格."""
    clean_name = name.strip()
    if not clean_name:
        return _toast_response(templates, request, "文件夹名称不能为空", is_error=True)
    try:
        await run_in_threadpool(service.create_folder, clean_name, parent_id=parent_id)
        ctx = await run_in_threadpool(
            _load_folder_context,
            service,
            settings,
            folder_id=parent_id,
        )
    except Exception as exc:
        return _toast_response(templates, request, f"新建文件夹失败: {exc}", is_error=True)

    return templates.TemplateResponse(request, "partials/file_table.html", ctx)


@router.post("/ui/files/{file_id}/rename", response_class=HTMLResponse)
async def rename_file_action(
    request: Request,
    file_id: str,
    templates: TemplatesDep,
    settings: SettingsDep,
    service: FileServiceDep,
    parent_id: str = Form(default=""),
    new_name: str = Form(default=""),
) -> HTMLResponse:
    """重命名文件或文件夹并刷新表格."""
    prompt_value = request.headers.get("HX-Prompt", "").strip()
    target_name = (new_name or prompt_value).strip()
    if not target_name:
        return _toast_response(templates, request, "新名称不能为空", is_error=True)
    try:
        await run_in_threadpool(service.rename, file_id, target_name)
        ctx = await run_in_threadpool(
            _load_folder_context,
            service,
            settings,
            folder_id=parent_id,
        )
    except Exception as exc:
        return _toast_response(templates, request, f"重命名失败: {exc}", is_error=True)

    return templates.TemplateResponse(request, "partials/file_table.html", ctx)


@router.post("/ui/files/delete", response_class=HTMLResponse)
async def delete_files_action(
    request: Request,
    templates: TemplatesDep,
    settings: SettingsDep,
    service: FileServiceDep,
    ids: Annotated[list[str], Form()] = [],  # noqa: B006
    parent_id: str = Form(default=""),
) -> HTMLResponse:
    """删除一个或多个文件/文件夹 (移入回收站) 并刷新表格."""
    clean_ids = [item.strip() for item in ids if item.strip()]
    if not clean_ids:
        return _toast_response(templates, request, "请先选择要删除的项目", is_error=True)
    try:
        await run_in_threadpool(service.delete, clean_ids)
        ctx = await run_in_threadpool(
            _load_folder_context,
            service,
            settings,
            folder_id=parent_id,
        )
    except Exception as exc:
        return _toast_response(templates, request, f"删除失败: {exc}", is_error=True)

    return templates.TemplateResponse(request, "partials/file_table.html", ctx)


@router.post("/ui/files/{file_id}/download", response_class=HTMLResponse)
async def download_file_action(
    request: Request,
    file_id: str,
    templates: TemplatesDep,
    settings: SettingsDep,
    repository: RepositoryDep,
    output_dir: str = Form(default=""),
) -> HTMLResponse:
    """提交下载任务."""
    target_dir = output_dir.strip() or str(settings.data_dir / "downloads")
    payload: dict[str, Any] = {
        "file_id": file_id,
        "output_dir": target_dir,
    }
    if settings.default_profile:
        payload["profile"] = settings.default_profile
    await repository.create(kind=JobKind.DOWNLOAD, payload=payload)
    return _toast_response(templates, request, "已提交任务，可前往任务中心查看")


@router.post("/ui/upload", response_class=HTMLResponse)
async def upload_file_action(
    request: Request,
    templates: TemplatesDep,
    settings: SettingsDep,
    repository: RepositoryDep,
    local_path: str = Form(...),
    parent_id: str = Form(default=""),
) -> HTMLResponse:
    """校验本机路径存在后提交上传任务."""
    raw_path = local_path.strip()
    if not raw_path or not Path(raw_path).exists():
        return _toast_response(templates, request, f"本机路径不存在: {raw_path}", is_error=True)

    payload: dict[str, Any] = {
        "path": raw_path,
        "parent_id": parent_id,
    }
    if settings.default_profile:
        payload["profile"] = settings.default_profile
    await repository.create(kind=JobKind.UPLOAD, payload=payload)
    return _toast_response(templates, request, "已提交上传任务，可前往任务中心查看")


_TERMINAL_STATUSES = frozenset({"succeeded", "failed", "cancelled"})
_STATUS_TABS = [
    {"value": "", "label": "全部"},
    {"value": "running", "label": "运行中"},
    {"value": "pending", "label": "排队"},
    {"value": "succeeded", "label": "成功"},
    {"value": "failed", "label": "失败"},
    {"value": "cancelled", "label": "已取消"},
]
_AUTH_CACHE: dict[str, tuple[float, bool]] = {}


def _serialize_job(job: Job) -> dict[str, Any]:
    progress_val = float(job.progress or 0.0)
    progress_pct = round(progress_val * 100) if progress_val <= 1.0 else round(progress_val)
    progress_pct = max(0, min(100, progress_pct))
    created = str(job.created_at)[:19].replace("T", " ") if job.created_at else "-"
    return {
        "id": job.id,
        "kind": job.kind,
        "status": job.status,
        "progress_pct": progress_pct,
        "message": job.message or "",
        "created_text": created,
        "error": job.error or "",
        "is_terminal": job.status in _TERMINAL_STATUSES,
    }


@router.get("/jobs", response_class=HTMLResponse)
async def jobs_page(
    request: Request,
    templates: TemplatesDep,
    settings: SettingsDep,
    repository: RepositoryDep,
    status: str = Query(default=""),
) -> HTMLResponse:
    """任务中心整页."""
    jobs = await repository.list_jobs(status=status or None, limit=50)
    return templates.TemplateResponse(
        request,
        "jobs.html",
        {
            "active_page": "jobs",
            "profile": settings.default_profile,
            "auth_warning": "",
            "current_status": status,
            "status_tabs": _STATUS_TABS,
            "jobs": [_serialize_job(j) for j in jobs],
        },
    )


@router.get("/ui/jobs", response_class=HTMLResponse)
async def jobs_partial(
    request: Request,
    templates: TemplatesDep,
    repository: RepositoryDep,
    status: str = Query(default=""),
) -> HTMLResponse:
    """任务列表局部片段."""
    jobs = await repository.list_jobs(status=status or None, limit=50)
    serialized = [_serialize_job(j) for j in jobs]
    response = templates.TemplateResponse(
        request,
        "partials/job_rows.html",
        {"jobs": serialized},
    )
    if not any(not j["is_terminal"] for j in serialized):
        response.headers["HX-Trigger"] = "jobsIdle"
    return response


@router.post("/ui/jobs/{job_id}/cancel", response_class=HTMLResponse)
async def cancel_job_action(
    request: Request,
    job_id: str,
    templates: TemplatesDep,
    repository: RepositoryDep,
) -> HTMLResponse:
    """取消任务并返回更新后的单行."""
    await repository.cancel(job_id)
    job = await repository.get(job_id)
    if job is None:
        return _toast_response(templates, request, f"任务不存在: {job_id}", is_error=True)
    return templates.TemplateResponse(
        request,
        "partials/job_rows.html",
        {"jobs": [_serialize_job(job)]},
    )


@router.get("/ui/status", response_class=HTMLResponse)
async def topbar_status(
    request: Request,
    templates: TemplatesDep,
    settings: SettingsDep,
    auth_service: AuthServiceDep,
) -> HTMLResponse:
    """顶栏登录状态 (缓存 30 秒)."""
    cache_key = settings.default_profile or "default"
    now = time.monotonic()
    cached = _AUTH_CACHE.get(cache_key)
    if cached is not None and (now - cached[0]) < 30.0:
        logged_in = cached[1]
    else:
        try:
            status = await run_in_threadpool(auth_service.get_status)
            logged_in = bool(getattr(status, "logged_in", False))
        except Exception:
            logged_in = False
        _AUTH_CACHE[cache_key] = (now, logged_in)

    return templates.TemplateResponse(
        request,
        "partials/status.html",
        {
            "profile": settings.default_profile,
            "logged_in": logged_in,
        },
    )


@router.get("/library", response_class=HTMLResponse)
async def library_page(
    request: Request,
    templates: TemplatesDep,
    settings: SettingsDep,
    repo: CatalogRepoDep,
    root: str = Query(default=""),
    sort: str = Query(default="size"),
    depth: int = Query(default=1, ge=1, le=5),
    q: str = Query(default=""),
) -> HTMLResponse:
    """按作者/文件夹浏览本地索引: 目录汇总与目录内搜索."""
    if sort not in _LIBRARY_SORTS:
        sort = "size"
    if not root:
        root = settings.library_roots[0] if settings.library_roots else "/"
    root = "/" + root.strip().strip("/") if root.strip().strip("/") else "/"
    profile = settings.default_profile or "default"
    service = CatalogService(repo)
    folders = await service.folder_stats(root, depth=depth, sort=sort, profile=profile)  # type: ignore[arg-type]
    results: list[dict[str, Any]] = []
    if q.strip():
        hits = await service.search(q.strip(), under=root, profile=profile, limit=100)
        results = [
            {"path": h.path, "kind": h.kind, "size_text": _format_bytes(h.size_bytes)} for h in hits
        ]
    segments = [s for s in root.strip("/").split("/") if s]
    crumbs = [{"name": "/", "path": "/"}] + [
        {"name": seg, "path": "/" + "/".join(segments[: i + 1])} for i, seg in enumerate(segments)
    ]
    rows = [
        {
            "name": f.name if f.path != root or len(folders) == 1 else "(直属文件)",
            "path": f.path,
            "is_self": f.path == root,
            "files": f.files,
            "size_text": _format_bytes(f.total_bytes),
            "modified_text": f.last_modified.strftime("%Y-%m-%d") if f.last_modified else "-",
        }
        for f in folders
    ]
    return templates.TemplateResponse(
        request,
        "library.html",
        {
            "active_page": "library",
            "profile": settings.default_profile,
            "root": root,
            "sort": sort,
            "depth": depth,
            "q": q,
            "crumbs": crumbs,
            "rows": rows,
            "total_files": sum(f.files for f in folders),
            "total_size_text": _format_bytes(sum(f.total_bytes for f in folders)),
            "results": results,
            "sorts": _LIBRARY_SORTS,
        },
    )
