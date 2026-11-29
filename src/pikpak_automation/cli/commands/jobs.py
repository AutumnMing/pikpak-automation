"""本地异步任务子命令."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Annotated, Any

import typer

from ...core.config import Settings
from ...services.file_service import FileService
from ...tasks import JobInfo, JobKind, JobStatus
from .. import common

jobs_app = typer.Typer(
    name="jobs",
    help="本地异步任务管理。",
    no_args_is_help=True,
)


@jobs_app.command("upload")
def jobs_upload(
    path: Annotated[Path, typer.Argument(help="本地文件或目录")],
    parent_id: Annotated[str, typer.Option("-p", "--parent", help="目标文件夹 ID")] = "",
    name: Annotated[str | None, typer.Option("-n", "--name", help="远端名称")] = None,
    parallel: Annotated[int, typer.Option("--parallel", help="并发分片数")] = 3,
    part_size: Annotated[
        str | None,
        typer.Option("--part-size", help="分片大小，例如 8MB"),
    ] = None,
    max_attempts: Annotated[
        int,
        typer.Option("--max-attempts", help="最大尝试次数"),
    ] = 3,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """提交本地上传任务。"""
    with common.command_errors():
        if not path.exists():
            raise FileNotFoundError(f"本地路径不存在: {path}")
        settings = common.get_settings()
        resolved_parent = (
            FileService(common.build_client(settings)).resolve_target(parent_id, kind="folder")
            if parent_id.startswith("/")
            else parent_id
        )
        payload: dict[str, Any] = {
            "path": str(path),
            "parent_id": resolved_parent,
            "name": name,
            "parallel": parallel,
            "part_size": part_size,
        }
        if (profile := common.get_active_profile()) is not None:
            payload["profile"] = profile
        info = asyncio.run(_submit_job(settings, JobKind.UPLOAD.value, payload, max_attempts))
        _print_submitted_job(info, json_output)


@jobs_app.command("download")
def jobs_download(
    file_id: Annotated[str, typer.Argument(help="云端文件 ID")],
    output: Annotated[
        str | None,
        typer.Option("-o", "--output", help="输出路径"),
    ] = None,
    parallel: Annotated[int, typer.Option("--parallel", help="每文件连接数 1-8")] = 8,
    max_attempts: Annotated[
        int,
        typer.Option("--max-attempts", help="最大尝试次数"),
    ] = 3,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """提交本地下载任务。"""
    with common.command_errors():
        settings = common.get_settings()
        resolved_file_id = (
            FileService(common.build_client(settings)).resolve_target(file_id)
            if file_id.startswith("/")
            else file_id
        )
        payload: dict[str, Any] = {
            "file_id": resolved_file_id,
            "output": output,
            "parallel": parallel,
        }
        if (profile := common.get_active_profile()) is not None:
            payload["profile"] = profile
        info = asyncio.run(_submit_job(settings, JobKind.DOWNLOAD.value, payload, max_attempts))
        _print_submitted_job(info, json_output)


@jobs_app.command("catalog-sync")
def jobs_catalog_sync(
    target: Annotated[str, typer.Argument(help="起始目录 ID 或 /路径，空表示全盘")] = "",
    page_size: Annotated[
        int,
        typer.Option("--page-size", min=10, max=1000, help="每次拉取条数"),
    ] = 500,
    max_attempts: Annotated[
        int,
        typer.Option("--max-attempts", help="最大尝试次数"),
    ] = 3,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """提交本地索引同步任务。"""
    with common.command_errors():
        settings = common.get_settings()
        payload: dict[str, Any] = {
            "target": target,
            "page_size": page_size,
        }
        if (profile := common.get_active_profile()) is not None:
            payload["profile"] = profile
        info = asyncio.run(_submit_job(settings, JobKind.CATALOG_SYNC.value, payload, max_attempts))
        _print_submitted_job(info, json_output)


@jobs_app.command("ls")
def jobs_ls(
    status: Annotated[
        str | None,
        typer.Option("-s", "--status", help="按状态过滤"),
    ] = None,
    kind: Annotated[
        str | None,
        typer.Option("-k", "--kind", help="按类型过滤"),
    ] = None,
    limit: Annotated[int, typer.Option("-l", "--limit", help="最多返回条数")] = 50,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """列出本地异步任务。"""
    with common.command_errors():
        infos = asyncio.run(_list_jobs(common.get_settings(), status, kind, limit))
        if json_output:
            typer.echo(
                json.dumps(
                    [info.model_dump(mode="json") for info in infos],
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return
        if not infos:
            typer.echo("没有任务")
        for info in infos:
            typer.echo(
                f"{info.status.value:<10} {info.kind:<10} {info.progress:>5.0%}  "
                f"{info.id}  {info.message or ''}"
            )


@jobs_app.command("get")
def jobs_get(
    job_id: Annotated[str, typer.Argument(help="任务 ID")],
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """查看本地异步任务详情。"""
    with common.command_errors():
        info = asyncio.run(_get_job(common.get_settings(), job_id))
        if info is None:
            raise ValueError(f"任务不存在: {job_id}")
        if json_output:
            typer.echo(info.model_dump_json(indent=2))
            return
        typer.secho(f"任务：{info.id}", fg=typer.colors.GREEN)
        typer.echo(f"类型：{info.kind}")
        typer.echo(f"状态：{info.status.value}")
        typer.echo(f"进度：{info.progress:.0%}")
        typer.echo(f"尝试：{info.attempts}/{info.max_attempts}")
        if info.message:
            typer.echo(f"消息：{info.message}")
        if info.error:
            typer.secho(f"错误：{info.error}", fg=typer.colors.RED, err=True)
        typer.echo(f"参数：{json.dumps(info.payload, ensure_ascii=False)}")
        if info.result is not None:
            typer.echo(f"结果：{json.dumps(info.result, ensure_ascii=False)}")


@jobs_app.command("cancel")
def jobs_cancel(
    job_id: Annotated[str, typer.Argument(help="任务 ID")],
) -> None:
    """取消本地异步任务。"""
    with common.command_errors():
        if not asyncio.run(_cancel_job(common.get_settings(), job_id)):
            raise ValueError(f"任务不存在或已结束: {job_id}")
        typer.secho(f"已取消任务：{job_id}", fg=typer.colors.GREEN)


@jobs_app.command("watch")
def jobs_watch(
    job_id: Annotated[str, typer.Argument(help="任务 ID")],
    interval: Annotated[float, typer.Option("--interval", help="轮询间隔秒数")] = 1.0,
) -> None:
    """实时查看本地异步任务状态。"""
    with common.command_errors():
        final = asyncio.run(_watch_job(common.get_settings(), job_id, interval))
        if final != JobStatus.SUCCEEDED:
            raise typer.Exit(code=1)


async def _submit_job(
    settings: Settings,
    kind: str,
    payload: dict[str, Any],
    max_attempts: int,
) -> JobInfo:
    async with common.job_repository(settings) as repository:
        job = await repository.create(kind, payload, max_attempts=max_attempts)
        return JobInfo.model_validate(job)


async def _list_jobs(
    settings: Settings,
    status: str | None,
    kind: str | None,
    limit: int,
) -> list[JobInfo]:
    async with common.job_repository(settings) as repository:
        jobs = await repository.list_jobs(status=status, kind=kind, limit=limit)
        return [JobInfo.model_validate(job) for job in jobs]


async def _get_job(settings: Settings, job_id: str) -> JobInfo | None:
    async with common.job_repository(settings) as repository:
        job = await repository.get(job_id)
        return JobInfo.model_validate(job) if job is not None else None


async def _cancel_job(settings: Settings, job_id: str) -> bool:
    async with common.job_repository(settings) as repository:
        return await repository.cancel(job_id)


async def _watch_job(settings: Settings, job_id: str, interval: float) -> JobStatus:
    is_tty = sys.stdout.isatty()
    async with common.job_repository(settings) as repository:
        while True:
            job = await repository.get(job_id)
            if job is None:
                raise ValueError(f"任务不存在: {job_id}")
            info = JobInfo.model_validate(job)
            line = _format_watch_line(info)
            if is_tty:
                typer.echo(f"\r{line:<72}", nl=False)
            else:
                typer.echo(line)
            if info.status in {
                JobStatus.SUCCEEDED,
                JobStatus.FAILED,
                JobStatus.CANCELLED,
            }:
                if is_tty:
                    typer.echo()
                if info.error:
                    typer.secho(info.error, fg=typer.colors.RED, err=True)
                return info.status
            await asyncio.sleep(max(0.2, interval))


def _format_watch_line(info: JobInfo) -> str:
    width = 20
    filled = max(0, min(width, round(info.progress * width)))
    bar = "=" * filled + "-" * (width - filled)
    return f"[{bar}] {info.progress:>4.0%}  {info.status.value:<10} {info.message or ''}"


def _print_submitted_job(info: JobInfo, json_output: bool) -> None:
    if json_output:
        typer.echo(info.model_dump_json(indent=2))
        return
    typer.secho(f"已提交任务：{info.id}", fg=typer.colors.GREEN)
    typer.echo(f"类型：{info.kind}")
    typer.echo("使用 'pk worker' 启动 Worker 处理任务")
