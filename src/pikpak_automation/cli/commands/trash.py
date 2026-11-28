"""回收站管理子命令."""

from __future__ import annotations

from typing import Annotated

import typer

from ...services.file_service import FileService
from .. import common

trash_app = typer.Typer(
    name="trash",
    help="回收站管理。",
    no_args_is_help=True,
)


@trash_app.command("ls")
def trash_ls(
    limit: Annotated[int, typer.Option("-l", "--limit", help="每页数量")] = 100,
    token: Annotated[str | None, typer.Option("-t", "--token", help="翻页令牌")] = None,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """列出回收站内容。"""
    with common.command_errors():
        page = FileService(common.build_client(common.get_settings())).list_trash(
            limit=limit,
            token=token,
        )
        if json_output:
            typer.echo(page.model_dump_json(indent=2))
            return
        if not page.files:
            typer.echo("回收站为空")
        for item in page.files:
            typer.echo(
                f"{item.kind or '-':<7} {item.size or '-':>10}  {item.id}  "
                f"{item.name}  删除于:{item.delete_time or '-'}"
            )
        if page.next_page_token:
            typer.echo(f"\n下一页令牌：{page.next_page_token}")


@trash_app.command("restore")
def trash_restore(
    file_ids: Annotated[list[str], typer.Argument(help="要恢复的文件或文件夹 ID")],
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """从回收站恢复文件或文件夹。"""
    with common.command_errors():
        if not file_ids:
            raise ValueError("至少需要一个文件 ID")
        result = FileService(common.build_client(common.get_settings())).restore_trash(file_ids)
        if json_output:
            typer.echo(result.model_dump_json(indent=2))
            return
        typer.secho(f"已提交恢复请求：{result.status or 'ok'}", fg=typer.colors.GREEN)
        if result.ids:
            typer.echo(f"恢复 ID：{', '.join(result.ids)}")
