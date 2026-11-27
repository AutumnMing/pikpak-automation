"""分享管理子命令."""

from __future__ import annotations

import json
from typing import Annotated

import typer

from ...services.share_service import ShareService
from .. import common

share_app = typer.Typer(
    name="share",
    help="分享管理。",
    no_args_is_help=True,
)


@share_app.command("create")
def share_create(
    file_ids: Annotated[list[str], typer.Argument(help="要分享的文件或文件夹 ID")],
    title: Annotated[str | None, typer.Option("-t", "--title", help="分享标题")] = None,
    expiration: Annotated[
        int,
        typer.Option("-e", "--expiration", help="有效期天数，-1 表示永久"),
    ] = -1,
    password: Annotated[
        str | None,
        typer.Option("-p", "--password", help="自定义提取码"),
    ] = None,
    random_password: Annotated[
        bool,
        typer.Option("-P", "--random-password", help="随机提取码"),
    ] = False,
    restore_limit: Annotated[
        int,
        typer.Option("-r", "--restore-limit", help="保存次数限制，-1 表示不限"),
    ] = -1,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """创建分享链接。"""
    with common.command_errors():
        info = ShareService(common.build_client(common.get_settings())).create(
            file_ids,
            title=title,
            expiration=expiration,
            password=password,
            random_password=random_password,
            restore_limit=restore_limit,
        )
        if json_output:
            typer.echo(info.model_dump_json(indent=2))
            return
        if info.share_id:
            typer.echo(f"分享 ID：{info.share_id}")
        if info.share_url:
            typer.echo(f"链接：{info.share_url}")
        if info.pass_code:
            typer.echo(f"提取码：{info.pass_code}")
        if info.share_text:
            typer.secho(f"分享文本：{info.share_text}", fg=typer.colors.GREEN)


@share_app.command("ls")
def share_ls(
    limit: Annotated[int, typer.Option("-l", "--limit", help="每页数量")] = 20,
    token: Annotated[str | None, typer.Option("--token", help="翻页令牌")] = None,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """列出我的分享。"""
    with common.command_errors():
        page = ShareService(common.build_client(common.get_settings())).list_shares(
            limit=limit,
            token=token,
        )
        if json_output:
            typer.echo(page.model_dump_json(indent=2))
            return
        if not page.shares:
            typer.echo("没有分享")
        for item in page.shares:
            typer.echo(
                f"{item.status or '-':<10} {item.share_id or '-':<20} "
                f"{item.title or '-'}  浏览:{item.views or 0}"
            )
        if page.next_page_token:
            typer.echo(f"\n下一页令牌：{page.next_page_token}")


@share_app.command("get")
def share_get(
    share_id: Annotated[str, typer.Argument(help="分享 ID")],
    password: Annotated[
        str | None,
        typer.Option("-p", "--password", help="提取码"),
    ] = None,
    parent_id: Annotated[
        str | None,
        typer.Option("--parent", help="子目录 ID"),
    ] = None,
    limit: Annotated[int, typer.Option("-l", "--limit", help="每页数量")] = 100,
    token: Annotated[str | None, typer.Option("--token", help="翻页令牌")] = None,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """查看分享详情。"""
    with common.command_errors():
        info = ShareService(common.build_client(common.get_settings())).get(
            share_id,
            password=password,
            parent_id=parent_id,
            limit=limit,
            token=token,
        )
        if json_output:
            typer.echo(info.model_dump_json(indent=2))
            return
        typer.secho(f"分享：{info.title or '-'}", fg=typer.colors.GREEN)
        typer.echo(f"状态：{info.status or '-'}")
        typer.echo(f"浏览：{info.views or 0}")
        typer.echo(
            f"保存次数剩余：{info.restore_count_left if info.restore_count_left is not None else '-'}"
        )
        typer.echo(f"有效期：{info.expiration if info.expiration is not None else '-'}")
        if info.file_list:
            typer.echo("文件列表：")
            for item in info.file_list:
                typer.echo(
                    f"  {item.kind or '-':<7} {item.size or '-':>10}  {item.id}  {item.name}"
                )
        else:
            typer.echo("文件列表：空")
        if info.next_page_token:
            typer.echo(f"\n下一页令牌：{info.next_page_token}")


@share_app.command("restore")
def share_restore(
    share_id: Annotated[str, typer.Argument(help="分享 ID")],
    password: Annotated[
        str | None,
        typer.Option("-p", "--password", help="提取码"),
    ] = None,
    parent_id: Annotated[
        str | None,
        typer.Option("--parent", help="保存到自己的目录 ID"),
    ] = None,
    file_ids: Annotated[
        str | None,
        typer.Option("-f", "--file-ids", help="只保存这些文件，逗号分隔"),
    ] = None,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """把分享文件保存到自己的网盘。"""
    with common.command_errors():
        result = ShareService(common.build_client(common.get_settings())).restore(
            share_id,
            password=password,
            parent_id=parent_id,
            file_ids=file_ids,
        )
        if json_output:
            typer.echo(result.model_dump_json(indent=2))
            return
        typer.secho(
            f"保存请求已提交：{result.restore_status or '-'}",
            fg=typer.colors.GREEN,
        )
        if result.file_id:
            typer.echo(f"文件 ID：{result.file_id}")
        if result.restore_task_id:
            typer.echo(f"任务 ID：{result.restore_task_id}")


@share_app.command("rm")
def share_rm(
    share_ids: Annotated[list[str], typer.Argument(help="分享 ID")],
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """删除分享。"""
    with common.command_errors():
        if not share_ids:
            raise ValueError("至少需要一个分享 ID")
        result = ShareService(common.build_client(common.get_settings())).delete(share_ids)
        if json_output:
            typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
            return
        typer.secho(f"已删除分享：{len(share_ids)} 个", fg=typer.colors.GREEN)


@share_app.command("history")
def share_history(
    limit: Annotated[int, typer.Option("-l", "--limit", help="每页数量")] = 20,
    token: Annotated[str | None, typer.Option("--token", help="翻页令牌")] = None,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """列出分享保存记录。"""
    with common.command_errors():
        page = ShareService(common.build_client(common.get_settings())).history(
            limit=limit,
            token=token,
        )
        if json_output:
            typer.echo(page.model_dump_json(indent=2))
            return
        if not page.records:
            typer.echo("没有保存记录")
        for record in page.records:
            typer.echo(
                f"{record.created or '-':<20} {record.share_id or '-':<20} {record.title or '-'}"
            )
        if page.next_page_token:
            typer.echo(f"\n下一页令牌：{page.next_page_token}")
