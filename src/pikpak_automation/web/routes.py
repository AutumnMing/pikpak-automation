"""Web UI 页面与 HTMX 片段路由."""

from __future__ import annotations

import shutil
import time
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool

from ..adapters.pikpak.client import PikPakClient
from ..adapters.sevenzip.runner import SevenZipNotFoundError, resolve_sevenzip_executable
from ..core.config import Settings
from ..services import AuthService, CatalogService
from ..services.cloud_task_service import CloudTaskService
from ..services.file_service import FileService
from ..services.library_service import LibraryService, parse_import_lines
from ..storage.catalog_repository import CatalogRepository, normalize_source_url
from ..storage.models import Job
from ..storage.repository import JobRepository
from ..tasks import JobKind
from .dependencies import (
    get_auth_service,
    get_file_service,
    get_pikpak_client,
    get_templates,
    get_web_catalog_repository,
    get_web_repository,
    get_web_settings,
)

router = APIRouter(include_in_schema=False)

TemplatesDep = Annotated[Jinja2Templates, Depends(get_templates)]
SettingsDep = Annotated[Settings, Depends(get_web_settings)]
PikPakClientDep = Annotated[PikPakClient, Depends(get_pikpak_client)]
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


@router.get("/ui/jobs/summary", response_class=HTMLResponse)
async def jobs_summary_partial(
    request: Request,
    templates: TemplatesDep,
    repository: RepositoryDep,
) -> HTMLResponse:
    """底部全局传输胶囊任务摘要片段."""
    running = await repository.list_jobs(status="running", limit=50)
    pending = await repository.list_jobs(status="pending", limit=50)
    running_count = len(running)
    pending_count = len(pending)
    active_count = running_count + pending_count
    avg_progress_pct = 0
    latest_label = ""
    if running_count > 0:
        serialized_running = [_serialize_job(j) for j in running]
        avg_progress_pct = round(sum(j["progress_pct"] for j in serialized_running) / running_count)
        first = serialized_running[0]
        latest_label = first["message"] or str(first["kind"])
    return templates.TemplateResponse(
        request,
        "partials/jobs_summary.html",
        {
            "running_count": running_count,
            "pending_count": pending_count,
            "active_count": active_count,
            "avg_progress_pct": avg_progress_pct,
            "latest_label": latest_label,
        },
    )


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


_URL_PREFIXES = ("http://", "https://", "magnet:")


def _list_local_profiles(settings: Settings) -> list[dict[str, Any]]:
    """扫描本地多账号 profile 目录."""
    base = settings.effective_profiles_dir
    items: list[dict[str, Any]] = []
    if not base.is_dir():
        return items
    for entry in sorted(base.iterdir(), key=lambda p: p.name):
        if not entry.is_dir():
            continue
        has_oauth = (entry / ".credentials.json").is_file()
        has_pat = (entry / ".pat.json").is_file()
        items.append(
            {
                "name": entry.name,
                "path": str(entry),
                "default": entry.name == settings.default_profile,
                "has_credentials": has_oauth or has_pat,
            }
        )
    return items


def _collect_diagnostics(settings: Settings, pikpak_client: PikPakClient) -> dict[str, Any]:
    """收集 pikpak CLI、7z 与 SQLite 环境诊断信息."""
    pikpak_path = settings.pikpak_cli_path or shutil.which("pikpak") or "未在 PATH 中找到"
    pikpak_ok = False
    pikpak_version = ""
    pikpak_detail = ""
    try:
        pikpak_version = pikpak_client.version()
        pikpak_ok = True
    except Exception as exc:
        pikpak_detail = str(exc)

    sevenzip_ok = False
    sevenzip_path = ""
    sevenzip_detail = ""
    try:
        sevenzip_path = str(resolve_sevenzip_executable(settings.sevenzip_path))
        sevenzip_ok = True
    except SevenZipNotFoundError as exc:
        sevenzip_detail = str(exc)

    db_url = settings.database_url
    db_path = db_url
    db_exists = False
    if ":///" in db_url:
        raw_db_path = db_url.split(":///", 1)[1]
        db_path = str(Path(raw_db_path))
        db_exists = Path(raw_db_path).is_file()

    return {
        "pikpak_ok": pikpak_ok,
        "pikpak_version": pikpak_version,
        "pikpak_detail": pikpak_detail,
        "pikpak_path": pikpak_path,
        "sevenzip_ok": sevenzip_ok,
        "sevenzip_path": sevenzip_path,
        "sevenzip_detail": sevenzip_detail,
        "db_path": db_path,
        "db_exists": db_exists,
    }


@router.get("/tasks", response_class=HTMLResponse)
async def tasks_page(
    request: Request,
    templates: TemplatesDep,
    settings: SettingsDep,
) -> HTMLResponse:
    """云下载与批量导入整页."""
    default_root = settings.library_roots[0] if settings.library_roots else ""
    return templates.TemplateResponse(
        request,
        "tasks.html",
        {
            "active_page": "tasks",
            "profile": settings.default_profile,
            "default_root": default_root,
        },
    )


@router.post("/ui/tasks/add", response_class=HTMLResponse)
async def add_cloud_task_action(
    request: Request,
    templates: TemplatesDep,
    settings: SettingsDep,
    pikpak_client: PikPakClientDep,
    catalog_repo: CatalogRepoDep,
    url: str = Form(...),
    to: str = Form(default=""),
    skip_existing: bool = Form(default=False),
) -> HTMLResponse:
    """提交单个云下载任务."""
    clean_url = url.strip()
    if not clean_url or not clean_url.lower().startswith(_URL_PREFIXES):
        return _toast_response(
            templates,
            request,
            "请输入有效的 http/https/magnet 链接",
            is_error=True,
        )

    clean_to = to.strip() or None
    profile = settings.default_profile or "default"
    try:
        if clean_to or skip_existing:
            library = LibraryService(
                pikpak_client,
                catalog_repo if skip_existing else None,
                profile=profile,
            )
            outcome = await library.add(clean_url, to=clean_to, skip_existing=skip_existing)
            if outcome.status == "skipped":
                return _toast_response(
                    templates,
                    request,
                    f"已跳过（索引中已存在）：{', '.join(outcome.existing)}",
                )
            task_id = outcome.task_id or "-"
            folder_note = f"（目录：{outcome.folder}）" if outcome.folder else ""
            return _toast_response(templates, request, f"已添加云下载任务：{task_id}{folder_note}")

        result = await run_in_threadpool(CloudTaskService(pikpak_client).add, clean_url)
        task_id = str(result.get("task_id") or "-")
        return _toast_response(templates, request, f"已添加云下载任务：{task_id}")
    except Exception as exc:
        return _toast_response(templates, request, f"添加云下载失败: {exc}", is_error=True)


@router.post("/ui/tasks/import/preview", response_class=HTMLResponse)
async def preview_task_import_action(
    request: Request,
    templates: TemplatesDep,
    settings: SettingsDep,
    catalog_repo: CatalogRepoDep,
    links_text: str = Form(default=""),
    root: str = Form(default=""),
    author: str = Form(default=""),
    skip_existing: bool = Form(default=False),
) -> HTMLResponse:
    """Dry-Run 预览批量导入清单的目标目录与查重结果."""
    try:
        items = parse_import_lines(
            links_text,
            root=root.strip() or None,
            default_author=author.strip() or None,
        )
    except ValueError as exc:
        return templates.TemplateResponse(
            request,
            "partials/task_import_preview.html",
            {"error": str(exc)},
        )

    if not items:
        return templates.TemplateResponse(
            request,
            "partials/task_import_preview.html",
            {"error": "清单中没有有效链接"},
        )

    profile = settings.default_profile or "default"
    seen: set[str] = set()
    preview_items: list[dict[str, Any]] = []
    duplicate_count = 0

    for url, to in items:
        norm = normalize_source_url(url)
        duplicate = False
        existing_text = ""
        if norm in seen:
            duplicate = True
            existing_text = "本批次重复"
        else:
            seen.add(norm)
            if skip_existing:
                hits = await catalog_repo.find_by_source_url(url, profile=profile)
                if hits:
                    duplicate = True
                    existing_text = ", ".join(h.path for h in hits[:3])
        if duplicate:
            duplicate_count += 1
        preview_items.append(
            {
                "url": url,
                "to": to,
                "duplicate": duplicate,
                "existing_text": existing_text,
            }
        )

    return templates.TemplateResponse(
        request,
        "partials/task_import_preview.html",
        {
            "mode": "preview",
            "items": preview_items,
            "duplicate_count": duplicate_count,
        },
    )


@router.post("/ui/tasks/import", response_class=HTMLResponse)
async def submit_task_import_action(
    request: Request,
    templates: TemplatesDep,
    settings: SettingsDep,
    repository: RepositoryDep,
    pikpak_client: PikPakClientDep,
    catalog_repo: CatalogRepoDep,
    links_text: str = Form(default=""),
    root: str = Form(default=""),
    author: str = Form(default=""),
    skip_existing: bool = Form(default=False),
    as_job: bool = Form(default=False),
) -> HTMLResponse:
    """提交批量导入（作为异步任务或立即批量入库）."""
    try:
        items = parse_import_lines(
            links_text,
            root=root.strip() or None,
            default_author=author.strip() or None,
        )
    except ValueError as exc:
        return templates.TemplateResponse(
            request,
            "partials/task_import_preview.html",
            {"error": str(exc)},
        )

    if not items:
        return templates.TemplateResponse(
            request,
            "partials/task_import_preview.html",
            {"error": "清单中没有有效链接"},
        )

    if as_job:
        payload: dict[str, Any] = {
            "items": [{"url": u, "to": t} for u, t in items],
            "skip_existing": skip_existing,
        }
        if settings.default_profile:
            payload["profile"] = settings.default_profile
        job = await repository.create(kind=JobKind.TASK_IMPORT, payload=payload)
        return _toast_response(
            templates,
            request,
            f"已提交批量导入任务：{job.id}（共 {len(items)} 条）",
        )

    profile = settings.default_profile or "default"
    library = LibraryService(
        pikpak_client,
        catalog_repo if skip_existing else None,
        profile=profile,
    )
    outcomes = await library.add_many(items, skip_existing=skip_existing)
    serialized = [
        {
            "url": o.url,
            "status": o.status,
            "folder": o.folder,
            "detail": o.error
            or (", ".join(o.existing) if o.existing else (o.task_id or o.folder or "")),
        }
        for o in outcomes
    ]
    return templates.TemplateResponse(
        request,
        "partials/task_import_preview.html",
        {
            "mode": "outcomes",
            "outcomes": serialized,
            "added_count": sum(1 for o in outcomes if o.status == "added"),
            "skipped_count": sum(1 for o in outcomes if o.status == "skipped"),
            "failed_count": sum(1 for o in outcomes if o.status == "failed"),
        },
    )


@router.get("/compress", response_class=HTMLResponse)
async def compress_page(
    request: Request,
    templates: TemplatesDep,
    settings: SettingsDep,
) -> HTMLResponse:
    """本地 7z 批量压缩整页."""
    return templates.TemplateResponse(
        request,
        "compress.html",
        {
            "active_page": "compress",
            "profile": settings.default_profile,
            "default_format": settings.compress_format,
            "default_level": settings.compress_level,
            "default_volume_size": settings.compress_volume_size or "",
            "default_delete_source": settings.compress_delete_source,
        },
    )


@router.post("/ui/compress", response_class=HTMLResponse)
async def submit_compress_action(
    request: Request,
    templates: TemplatesDep,
    settings: SettingsDep,
    repository: RepositoryDep,
    file_service: FileServiceDep,
    source_dir: str = Form(...),
    output_dir: str = Form(default=""),
    fmt: str = Form(default="7z"),
    level: int = Form(default=5),
    volume_size: str = Form(default=""),
    parent_id: str = Form(default=""),
    overwrite: bool = Form(default=False),
    delete_source: bool = Form(default=False),
) -> HTMLResponse:
    """校验参数并提交异步 7z 压缩任务."""
    raw_src = source_dir.strip()
    if not raw_src or not Path(raw_src).is_dir():
        return _toast_response(
            templates, request, f"源目录不存在或不是目录: {raw_src}", is_error=True
        )

    normalized_fmt = fmt.strip().lower()
    if normalized_fmt not in {"7z", "zip"}:
        return _toast_response(templates, request, f"不支持的压缩格式: {fmt}", is_error=True)

    if not 0 <= level <= 9:
        return _toast_response(
            templates, request, f"压缩级别必须在 0-9 之间: {level}", is_error=True
        )

    clean_parent = parent_id.strip()
    resolved_parent: str | None = None
    if clean_parent:
        if clean_parent.startswith("/"):
            try:
                resolved_parent = await run_in_threadpool(
                    file_service.resolve_target,
                    clean_parent,
                    kind="folder",
                )
            except Exception as exc:
                return _toast_response(
                    templates,
                    request,
                    f"解析上传目标目录失败: {exc}",
                    is_error=True,
                )
        else:
            resolved_parent = clean_parent

    payload: dict[str, Any] = {
        "source_dir": raw_src,
        "output_dir": output_dir.strip() or None,
        "format": normalized_fmt,
        "level": level,
        "volume_size": volume_size.strip() or None,
        "overwrite": overwrite,
        "delete_source": delete_source,
    }
    if resolved_parent is not None:
        upload_cfg: dict[str, Any] = {"parent_id": resolved_parent}
        if settings.default_profile:
            upload_cfg["profile"] = settings.default_profile
        payload["upload"] = upload_cfg

    job = await repository.create(kind=JobKind.COMPRESS, payload=payload)
    return _toast_response(templates, request, f"已提交压缩任务：{job.id}")


@router.get("/settings", response_class=HTMLResponse)
async def settings_page(
    request: Request,
    templates: TemplatesDep,
    settings: SettingsDep,
    pikpak_client: PikPakClientDep,
) -> HTMLResponse:
    """账号与环境诊断整页."""
    profiles = _list_local_profiles(settings)
    diagnostics = await run_in_threadpool(_collect_diagnostics, settings, pikpak_client)
    return templates.TemplateResponse(
        request,
        "settings.html",
        {
            "active_page": "settings",
            "profile": settings.default_profile,
            "active_profile": settings.default_profile,
            "profiles_dir": str(settings.effective_profiles_dir),
            "profiles": profiles,
            "library_roots": settings.library_roots,
            **diagnostics,
        },
    )
