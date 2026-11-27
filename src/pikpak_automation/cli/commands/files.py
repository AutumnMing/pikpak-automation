"""文件浏览、传输与目录操作命令."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Literal

import typer

from ...services.file_service import FileService
from ...services.transfer_service import TransferService
from .. import common


def list_files(
    folder_id: Annotated[str, typer.Argument(help="目录 ID，空表示根目录")] = "",
    limit: Annotated[int, typer.Option("-l", "--limit", help="每页数量")] = 100,
    token: Annotated[str | None, typer.Option("-t", "--token", help="翻页令牌")] = None,
    kind: Annotated[
        Literal["file", "folder"] | None,
        typer.Option("--type", help="只看 file 或 folder"),
    ] = None,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """列出目录内容。"""
    with common.command_errors():
        page = FileService(common.build_client(common.get_settings())).list_files(
            folder_id,
            limit=limit,
            token=token,
            kind=kind,
        )
        if json_output:
            typer.echo(page.model_dump_json(indent=2))
            return
        if not page.files:
            typer.echo("目录为空")
        for item in page.files:
            typer.echo(f"{item.kind or '-':<7} {item.size or '-':>10}  {item.id}  {item.name}")
        if page.next_page_token:
            typer.echo(f"\n下一页令牌：{page.next_page_token}")


def upload(
    path: Annotated[Path, typer.Argument(help="本地文件或目录")],
    parent_id: Annotated[str, typer.Option("-p", "--parent", help="目标文件夹 ID")] = "",
    name: Annotated[str | None, typer.Option("-n", "--name", help="远端名称")] = None,
    watch: Annotated[bool, typer.Option("-w", "--watch", help="等待处理完成")] = False,
    parallel: Annotated[int, typer.Option("--parallel", help="并发分片数")] = 3,
    part_size: Annotated[
        str | None,
        typer.Option("--part-size", help="分片大小，例如 8MB"),
    ] = None,
    timeout: Annotated[
        float | None,
        typer.Option("--timeout", help="超时秒数，默认不限制"),
    ] = None,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """上传本地文件或目录。"""
    with common.command_errors():
        result = TransferService(common.build_client(common.get_settings())).upload(
            path,
            parent_id=parent_id,
            name=name,
            wait=watch,
            parallel=parallel,
            part_size=part_size,
            timeout=timeout,
        )
        failed = result.failed or 0
        if json_output:
            typer.echo(result.model_dump_json(indent=2))
        elif result.files:
            typer.secho(
                f"上传完成：成功 {result.succeeded or 0} / 共 {result.total or 0}，失败 {failed}",
                fg=typer.colors.GREEN,
            )
        else:
            suffix = "（秒传）" if result.instant_upload else ""
            typer.secho(f"上传完成：{result.name or path.name}{suffix}", fg=typer.colors.GREEN)
        if result.task_id:
            typer.echo(f"任务 ID：{result.task_id}")
        if failed:
            raise typer.Exit(code=1)


def download(
    file_ids: Annotated[list[str], typer.Argument(help="文件 ID，可传多个")],
    output: Annotated[
        Path | None,
        typer.Option("-o", "--output", help="输出路径，仅单文件"),
    ] = None,
    parallel: Annotated[int, typer.Option("--parallel", help="每文件连接数 1-8")] = 8,
    timeout: Annotated[
        float | None,
        typer.Option("--timeout", help="超时秒数，默认不限制"),
    ] = None,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """下载文件到本地。"""
    with common.command_errors():
        paths = TransferService(common.build_client(common.get_settings())).download(
            file_ids,
            output=output,
            parallel=parallel,
            timeout=timeout,
        )
        if json_output:
            typer.echo(json.dumps([str(item) for item in paths], ensure_ascii=False, indent=2))
            return
        for item in paths:
            typer.secho(f"已保存：{item}", fg=typer.colors.GREEN)


def mkdir(
    name: Annotated[str, typer.Argument(help="文件夹名称")],
    parent_id: Annotated[str, typer.Option("-p", "--parent", help="父目录 ID")] = "",
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """创建文件夹。"""
    with common.command_errors():
        result = FileService(common.build_client(common.get_settings())).create_folder(
            name, parent_id=parent_id
        )
        if json_output:
            typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
            return
        typer.secho(f"已创建文件夹：{name}", fg=typer.colors.GREEN)


def mv(
    items: Annotated[
        list[str],
        typer.Argument(help="源 ID..., 最后一个是目标文件夹 ID"),
    ],
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """移动文件或文件夹。"""
    with common.command_errors():
        source_ids, target_id = _split_ids_and_target(items)
        result = FileService(common.build_client(common.get_settings())).move(source_ids, target_id)
        if json_output:
            typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
            return
        target = target_id or "根目录"
        typer.secho(f"已移动 {len(source_ids)} 项到 {target}", fg=typer.colors.GREEN)


def cp(
    items: Annotated[
        list[str],
        typer.Argument(help="源 ID..., 最后一个是目标文件夹 ID"),
    ],
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """复制文件或文件夹。"""
    with common.command_errors():
        source_ids, target_id = _split_ids_and_target(items)
        result = FileService(common.build_client(common.get_settings())).copy(source_ids, target_id)
        if json_output:
            typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
            return
        target = target_id or "根目录"
        typer.secho(f"已复制 {len(source_ids)} 项到 {target}", fg=typer.colors.GREEN)


def rm(
    file_ids: Annotated[list[str], typer.Argument(help="要删除的文件或文件夹 ID")],
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """把文件或文件夹移入回收站。"""
    with common.command_errors():
        if not file_ids:
            raise ValueError("至少需要一个文件 ID")
        result = FileService(common.build_client(common.get_settings())).delete(file_ids)
        if json_output:
            typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
            return
        typer.secho(f"已移入回收站：{len(file_ids)} 项", fg=typer.colors.GREEN)


def register(app: typer.Typer) -> None:
    """注册文件与传输命令到根 Typer 应用."""
    app.command("ls")(list_files)
    app.command()(upload)
    app.command()(download)
    app.command()(mkdir)
    app.command()(mv)
    app.command()(cp)
    app.command()(rm)


def _split_ids_and_target(items: list[str]) -> tuple[list[str], str]:
    if len(items) < 2:
        raise ValueError("至少需要一个源 ID 和一个目标文件夹 ID")
    return items[:-1], items[-1]
