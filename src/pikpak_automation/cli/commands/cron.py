"""Cron 定时任务子命令."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Annotated, Any

import typer

from ...core.config import Settings
from ...services.file_service import FileService
from ...tasks import JobKind, ScheduleInfo, next_cron_fire_time, validate_cron
from .. import common

cron_app = typer.Typer(
    name="cron",
    help="Cron 定时任务管理。",
    no_args_is_help=True,
)


@cron_app.command("add")
def cron_add(
    name: Annotated[str, typer.Argument(help="调度名称/ID")],
    cron: Annotated[str, typer.Option("--cron", help="5 段 Cron 表达式，使用 UTC")],
    kind: Annotated[
        str,
        typer.Option("--kind", help="任务类型: upload、download、compress 或 catalog_sync"),
    ],
    path: Annotated[
        Path | None,
        typer.Option("--path", help="上传或压缩的本地路径"),
    ] = None,
    parent_id: Annotated[
        str | None,
        typer.Option("-p", "--parent", help="上传目标文件夹 ID（compress 传入时启用自动上传）"),
    ] = None,
    remote_name: Annotated[
        str | None,
        typer.Option("--remote-name", help="上传远端名称"),
    ] = None,
    file_id: Annotated[
        str | None,
        typer.Option("--file-id", help="下载的文件 ID"),
    ] = None,
    output: Annotated[
        str | None,
        typer.Option("-o", "--output", help="下载输出路径"),
    ] = None,
    parallel: Annotated[
        int | None,
        typer.Option("--parallel", help="并发数"),
    ] = None,
    part_size: Annotated[
        str | None,
        typer.Option("--part-size", help="上传分片大小"),
    ] = None,
    output_dir: Annotated[
        Path | None,
        typer.Option("--output-dir", help="compress 输出目录"),
    ] = None,
    fmt: Annotated[
        str | None,
        typer.Option("--format", help="compress 压缩格式: 7z 或 zip"),
    ] = None,
    level: Annotated[
        int | None,
        typer.Option("--level", help="compress 压缩级别 0-9"),
    ] = None,
    volume_size: Annotated[
        str | None,
        typer.Option("--volume-size", help="compress 分卷大小"),
    ] = None,
    overwrite: Annotated[
        bool,
        typer.Option("--overwrite", help="compress 覆盖已存在的压缩包"),
    ] = False,
    delete_source: Annotated[
        bool | None,
        typer.Option("--delete-source/--no-delete-source", help="compress 校验及上传成功后删源"),
    ] = None,
    target: Annotated[
        str | None,
        typer.Option("--target", help="catalog_sync 起始目录 ID 或 /路径（默认全盘）"),
    ] = None,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """添加 Cron 任务。"""
    with common.command_errors():
        validate_cron(cron)
        settings = common.get_settings()
        resolved_parent: str | None = parent_id
        if kind in (JobKind.UPLOAD.value, JobKind.COMPRESS.value) and (
            parent_id is not None and parent_id.startswith("/")
        ):
            resolved_parent = FileService(common.build_client(settings)).resolve_target(
                parent_id,
                kind="folder",
            )
        resolved_file_id = (
            FileService(common.build_client(settings)).resolve_target(file_id)
            if kind == JobKind.DOWNLOAD.value and file_id is not None and file_id.startswith("/")
            else file_id
        )
        profile = common.get_active_profile()
        payload = _build_cron_payload(
            kind,
            settings=settings,
            path=path,
            parent_id=resolved_parent,
            remote_name=remote_name,
            file_id=resolved_file_id,
            output=output,
            parallel=parallel,
            part_size=part_size,
            output_dir=output_dir,
            fmt=fmt,
            level=level,
            volume_size=volume_size,
            overwrite=overwrite,
            delete_source=delete_source,
            target=target,
            profile=profile,
        )
        if profile is not None and kind != JobKind.COMPRESS.value:
            payload["profile"] = profile
        info = asyncio.run(_create_schedule(settings, name, kind, payload, cron))
        if json_output:
            typer.echo(info.model_dump_json(indent=2))
            return
        typer.secho(f"已添加 Cron 任务：{info.id}", fg=typer.colors.GREEN)
        typer.echo(f"类型：{info.kind}")
        typer.echo(f"Cron：{info.cron} (UTC)")
        typer.echo("重启 'pk worker' 后生效")


@cron_app.command("ls")
def cron_ls(
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """列出 Cron 任务。"""
    with common.command_errors():
        infos = asyncio.run(_list_schedules(common.get_settings()))
        if json_output:
            items: list[dict[str, Any]] = []
            for info in infos:
                data = info.model_dump(mode="json")
                next_fire = next_cron_fire_time(info.cron) if info.enabled else None
                data["next_run_at"] = next_fire.isoformat() if next_fire is not None else None
                items.append(data)
            typer.echo(json.dumps(items, ensure_ascii=False, indent=2))
            return
        if not infos:
            typer.echo("没有 Cron 任务")
        for info in infos:
            state = "enabled" if info.enabled else "disabled"
            next_fire = next_cron_fire_time(info.cron) if info.enabled else None
            next_label = next_fire.strftime("%Y-%m-%d %H:%MZ") if next_fire is not None else "-"
            typer.echo(
                f"{state:<8} {info.id:<20} {info.cron:<15} {next_label:<18} "
                f"{info.kind:<10} {json.dumps(info.payload, ensure_ascii=False)}"
            )


@cron_app.command("enable")
def cron_enable(
    name: Annotated[str, typer.Argument(help="调度名称")],
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """启用 Cron 任务。"""
    with common.command_errors():
        info = asyncio.run(_set_schedule_enabled(common.get_settings(), name, True))
        if json_output:
            typer.echo(info.model_dump_json(indent=2))
            return
        typer.secho(f"已启用 Cron 任务：{info.id}", fg=typer.colors.GREEN)
        typer.echo("重启 'pk worker' 后生效")


@cron_app.command("disable")
def cron_disable(
    name: Annotated[str, typer.Argument(help="调度名称")],
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """禁用 Cron 任务。"""
    with common.command_errors():
        info = asyncio.run(_set_schedule_enabled(common.get_settings(), name, False))
        if json_output:
            typer.echo(info.model_dump_json(indent=2))
            return
        typer.secho(f"已禁用 Cron 任务：{info.id}", fg=typer.colors.YELLOW)
        typer.echo("重启 'pk worker' 后生效")


@cron_app.command("rm")
def cron_rm(
    names: Annotated[list[str], typer.Argument(help="调度名称")],
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """删除 Cron 任务。"""
    with common.command_errors():
        if not names:
            raise ValueError("至少需要一个调度名称")
        removed, missing = asyncio.run(_delete_schedules(common.get_settings(), names))
        if json_output:
            typer.echo(
                json.dumps(
                    {"removed": removed, "missing": missing},
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            typer.secho(f"已删除 Cron 任务：{removed} 个", fg=typer.colors.GREEN)
            if missing:
                typer.secho(
                    f"未找到：{', '.join(missing)}",
                    fg=typer.colors.YELLOW,
                    err=True,
                )
        if removed == 0:
            raise typer.Exit(code=1)


async def _create_schedule(
    settings: Settings,
    schedule_id: str,
    kind: str,
    payload: dict[str, Any],
    cron: str,
) -> ScheduleInfo:
    async with common.job_repository(settings) as repository:
        schedule = await repository.create_schedule(schedule_id, kind, cron, payload)
        return ScheduleInfo.model_validate(schedule)


async def _list_schedules(settings: Settings) -> list[ScheduleInfo]:
    async with common.job_repository(settings) as repository:
        schedules = await repository.list_schedules()
        return [ScheduleInfo.model_validate(schedule) for schedule in schedules]


async def _set_schedule_enabled(
    settings: Settings,
    schedule_id: str,
    enabled: bool,
) -> ScheduleInfo:
    async with common.job_repository(settings) as repository:
        schedule = await repository.set_schedule_enabled(schedule_id, enabled)
        if schedule is None:
            raise ValueError(f"Cron 任务不存在: {schedule_id}")
        return ScheduleInfo.model_validate(schedule)


async def _delete_schedules(
    settings: Settings,
    names: list[str],
) -> tuple[int, list[str]]:
    removed = 0
    missing: list[str] = []
    async with common.job_repository(settings) as repository:
        for name in names:
            if await repository.delete_schedule(name):
                removed += 1
            else:
                missing.append(name)
    return removed, missing


def _build_cron_payload(
    kind: str,
    *,
    settings: Settings,
    path: Path | None,
    parent_id: str | None,
    remote_name: str | None,
    file_id: str | None,
    output: str | None,
    parallel: int | None,
    part_size: str | None,
    output_dir: Path | None,
    fmt: str | None,
    level: int | None,
    volume_size: str | None,
    overwrite: bool,
    delete_source: bool | None,
    target: str | None,
    profile: str | None,
) -> dict[str, Any]:
    if kind == JobKind.UPLOAD.value:
        if path is None:
            raise ValueError("upload 调度需要 --path")
        return {
            "path": str(path),
            "parent_id": parent_id or "",
            "name": remote_name,
            "parallel": parallel if parallel is not None else 3,
            "part_size": part_size,
        }
    if kind == JobKind.DOWNLOAD.value:
        if not file_id:
            raise ValueError("download 调度需要 --file-id")
        return {
            "file_id": file_id,
            "output": output,
            "parallel": parallel if parallel is not None else 8,
        }
    if kind == JobKind.COMPRESS.value:
        if path is None:
            raise ValueError("compress 调度需要 --path")
        payload: dict[str, Any] = {
            "source_dir": str(path),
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
        if parent_id is not None:
            upload_cfg: dict[str, Any] = {
                "parent_id": parent_id,
                "parallel": parallel if parallel is not None else 3,
                "part_size": part_size,
            }
            if profile is not None:
                upload_cfg["profile"] = profile
            payload["upload"] = upload_cfg
        return payload
    if kind == JobKind.CATALOG_SYNC.value:
        return {"target": target or ""}
    raise ValueError("--kind 只能是 upload、download、compress 或 catalog_sync")
