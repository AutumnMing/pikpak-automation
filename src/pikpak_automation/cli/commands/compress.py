"""本地批量压缩子命令."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Annotated, Any

import typer

from ...adapters.sevenzip.runner import SevenZipRunner
from ...core.config import Settings
from ...services.compress_service import CompressResult, CompressService, delete_local_path
from ...services.file_service import FileService
from ...tasks import JobInfo, JobKind, build_transfer_service
from .. import common

compress_app = typer.Typer(
    name="compress",
    help="本地批量压缩（7-Zip）。",
    no_args_is_help=True,
)


@compress_app.command("run")
def compress_run(
    source_dir: Annotated[Path, typer.Argument(help="源目录（压缩第一层子文件/子目录）")],
    output_dir: Annotated[
        Path | None,
        typer.Option("-o", "--output", help="输出目录，默认 <source_dir>_compressed"),
    ] = None,
    fmt: Annotated[
        str | None,
        typer.Option("-t", "--format", help="压缩格式: 7z 或 zip"),
    ] = None,
    level: Annotated[
        int | None,
        typer.Option("-l", "--level", help="压缩级别 0-9"),
    ] = None,
    volume_size: Annotated[
        str | None,
        typer.Option("-v", "--volume-size", help="分卷大小，例如 500m"),
    ] = None,
    overwrite: Annotated[
        bool,
        typer.Option("--overwrite", help="覆盖已存在的压缩包"),
    ] = False,
    delete_source: Annotated[
        bool | None,
        typer.Option("--delete-source/--no-delete-source", help="校验及上传成功后删除源文件"),
    ] = None,
    ask_password: Annotated[
        bool,
        typer.Option("--ask-password", help="交互式输入压缩密码（隐藏输入）"),
    ] = False,
    parent_id: Annotated[
        str | None,
        typer.Option("-p", "--parent", help="压缩成功后上传到 PikPak 的目标文件夹 ID 或路径"),
    ] = None,
    parallel: Annotated[int, typer.Option("--parallel", help="上传并发分片数")] = 3,
    part_size: Annotated[
        str | None,
        typer.Option("--part-size", help="上传分片大小，例如 8MB"),
    ] = None,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """同步执行本地批量压缩（可选自动上传）."""
    with common.command_errors():
        settings = common.get_settings()
        if not source_dir.is_dir():
            raise ValueError(f"源目录不存在或不是目录: {source_dir}")

        resolved_parent = _resolve_optional_parent(settings, parent_id)
        password = _resolve_sync_password(settings, ask_password=ask_password)
        effective_fmt = fmt or settings.compress_format
        effective_level = level if level is not None else settings.compress_level
        effective_volume = volume_size if volume_size is not None else settings.compress_volume_size
        effective_delete = (
            delete_source if delete_source is not None else settings.compress_delete_source
        )

        service = CompressService(SevenZipRunner(executable=settings.sevenzip_path))
        result = service.compress_batch(
            source_dir,
            output_dir=output_dir,
            fmt=effective_fmt,
            level=effective_level,
            volume_size=effective_volume,
            password=password,
            overwrite=overwrite,
            delete_source=effective_delete,
            defer_delete_source=resolved_parent is not None,
            verify=True,
        )

        uploaded: list[dict[str, Any]] = []
        if resolved_parent is not None and result.ok:
            transfer = build_transfer_service(settings, profile=common.get_active_profile())
            for item in [*result.compressed, *result.skipped]:
                if not item.archives:
                    continue
                for archive in item.archives:
                    res = transfer.upload(
                        Path(archive),
                        parent_id=resolved_parent,
                        wait=True,
                        parallel=parallel,
                        part_size=part_size,
                    )
                    uploaded.append(res.model_dump())
                if effective_delete:
                    delete_local_path(Path(item.source))
                    item.deleted_source = True

        if json_output:
            data = result.model_dump()
            if resolved_parent is not None:
                data["uploaded"] = uploaded
            typer.echo(json.dumps(data, ensure_ascii=False, indent=2))
        else:
            _print_compress_result(result, uploaded_count=len(uploaded))

        if not result.ok:
            raise typer.Exit(code=1)


@compress_app.command("submit")
def compress_submit(
    source_dir: Annotated[Path, typer.Argument(help="源目录（压缩第一层子文件/子目录）")],
    output_dir: Annotated[
        Path | None,
        typer.Option("-o", "--output", help="输出目录，默认 <source_dir>_compressed"),
    ] = None,
    fmt: Annotated[
        str | None,
        typer.Option("-t", "--format", help="压缩格式: 7z 或 zip"),
    ] = None,
    level: Annotated[
        int | None,
        typer.Option("-l", "--level", help="压缩级别 0-9"),
    ] = None,
    volume_size: Annotated[
        str | None,
        typer.Option("-v", "--volume-size", help="分卷大小，例如 500m"),
    ] = None,
    overwrite: Annotated[
        bool,
        typer.Option("--overwrite", help="覆盖已存在的压缩包"),
    ] = False,
    delete_source: Annotated[
        bool | None,
        typer.Option("--delete-source/--no-delete-source", help="校验及上传成功后删除源文件"),
    ] = None,
    parent_id: Annotated[
        str | None,
        typer.Option("-p", "--parent", help="压缩成功后派生上传任务的目标文件夹 ID 或路径"),
    ] = None,
    parallel: Annotated[int, typer.Option("--parallel", help="派生上传任务的并发分片数")] = 3,
    part_size: Annotated[
        str | None,
        typer.Option("--part-size", help="派生上传任务的分片大小"),
    ] = None,
    max_attempts: Annotated[
        int,
        typer.Option("--max-attempts", help="最大尝试次数"),
    ] = 3,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """提交本地批量压缩异步任务."""
    with common.command_errors():
        if not source_dir.is_dir():
            raise ValueError(f"源目录不存在或不是目录: {source_dir}")
        settings = common.get_settings()
        resolved_parent = _resolve_optional_parent(settings, parent_id)

        payload: dict[str, Any] = {
            "source_dir": str(source_dir),
            "output_dir": str(output_dir) if output_dir is not None else None,
            "format": fmt or settings.compress_format,
            "level": level if level is not None else settings.compress_level,
            "volume_size": (
                volume_size if volume_size is not None else settings.compress_volume_size
            ),
            "overwrite": overwrite,
            "delete_source": (
                delete_source if delete_source is not None else settings.compress_delete_source
            ),
        }
        if resolved_parent is not None:
            upload_cfg: dict[str, Any] = {
                "parent_id": resolved_parent,
                "parallel": parallel,
                "part_size": part_size,
            }
            if (profile := common.get_active_profile()) is not None:
                upload_cfg["profile"] = profile
            payload["upload"] = upload_cfg

        info = asyncio.run(_submit_job(settings, JobKind.COMPRESS.value, payload, max_attempts))
        if json_output:
            typer.echo(info.model_dump_json(indent=2))
            return
        typer.secho(f"已提交压缩任务：{info.id}", fg=typer.colors.GREEN)
        typer.echo(f"状态：{info.status.value}")


def _resolve_optional_parent(settings: Settings, parent_id: str | None) -> str | None:
    if parent_id is None:
        return None
    if parent_id.startswith("/"):
        return FileService(common.build_client(settings)).resolve_target(
            parent_id,
            kind="folder",
        )
    return parent_id


def _resolve_sync_password(settings: Settings, *, ask_password: bool) -> str | None:
    if ask_password:
        entered = str(typer.prompt("压缩密码", hide_input=True, confirmation_prompt=True, err=True))
        return entered or None
    return settings.compress_password


def _print_compress_result(result: CompressResult, *, uploaded_count: int) -> None:
    typer.echo(
        f"压缩完成: 共 {result.total} 项，"
        f"成功 {len(result.compressed)}，跳过 {len(result.skipped)}，失败 {len(result.failed)}"
    )
    if uploaded_count:
        typer.echo(f"已上传文件数：{uploaded_count}")
    for item in result.failed:
        typer.secho(f"失败：{item.source} -> {item.error}", fg=typer.colors.RED, err=True)


async def _submit_job(
    settings: Settings,
    kind: str,
    payload: dict[str, Any],
    max_attempts: int,
) -> JobInfo:
    async with common.job_repository(settings) as repository:
        job = await repository.create(kind, payload, max_attempts=max_attempts)
        return JobInfo.model_validate(job)
