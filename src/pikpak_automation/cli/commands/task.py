"""云下载任务子命令."""

from __future__ import annotations

import json
from typing import Annotated

import typer

from ...services.cloud_task_service import CloudTaskService
from .. import common

task_app = typer.Typer(
    name="task",
    help="云下载任务管理。",
    no_args_is_help=True,
)


@task_app.command("add")
def task_add(
    url: Annotated[str, typer.Argument(help="磁力或 HTTP/HTTPS 链接")],
    parent_id: Annotated[str, typer.Option("-p", "--parent", help="目标文件夹 ID")] = "",
    watch: Annotated[bool, typer.Option("-w", "--watch", help="创建后监控进度")] = False,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """添加云下载任务。"""
    with common.command_errors():
        if json_output and watch:
            raise ValueError("--json 与 --watch 不能同时使用")
        service = CloudTaskService(common.build_client(common.get_settings()))
        result = service.add(url, parent_id=parent_id)
        if json_output:
            typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
            return
        task_id = str(result.get("task_id") or "")
        file_name = result.get("file_name")
        typer.secho(f"已添加任务：{task_id or '-'}", fg=typer.colors.GREEN)
        if file_name:
            typer.echo(f"文件名：{file_name}")
        if watch:
            if not task_id:
                raise ValueError("CLI 未返回 task_id，无法监控任务")
            _watch_task(service, task_id)


@task_app.command("ls")
def task_ls(
    phase: Annotated[
        str | None,
        typer.Option("-s", "--phase", help="pending/running/error/complete，逗号分隔"),
    ] = None,
    limit: Annotated[int, typer.Option("-l", "--limit", help="每页数量")] = 20,
    token: Annotated[str | None, typer.Option("--token", help="翻页令牌")] = None,
    task_type: Annotated[str, typer.Option("-t", "--type", help="任务类型")] = "offline",
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """列出云下载任务。"""
    with common.command_errors():
        page = CloudTaskService(common.build_client(common.get_settings())).list_tasks(
            status=phase,
            limit=limit,
            token=token,
            task_type=task_type,
        )
        if json_output:
            typer.echo(page.model_dump_json(indent=2))
            return
        if not page.tasks:
            typer.echo("没有任务")
        for task in page.tasks:
            progress = str(task.progress) if task.progress is not None else "-"
            typer.echo(f"{task.status or '-':<10} {progress:>6}  {task.id}  {task.name or '-'}")
        if page.next_page_token:
            typer.echo(f"\n下一页令牌：{page.next_page_token}")


@task_app.command("get")
def task_get(
    task_id: Annotated[str, typer.Argument(help="任务 ID")],
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """查看云下载任务详情。"""
    with common.command_errors():
        task = CloudTaskService(common.build_client(common.get_settings())).get(task_id)
        if json_output:
            typer.echo(task.model_dump_json(indent=2))
            return
        typer.secho(f"任务：{task.name or '-'}", fg=typer.colors.GREEN)
        typer.echo(f"ID：{task.id}")
        typer.echo(f"状态：{task.status or '-'}")
        typer.echo(f"进度：{task.progress if task.progress is not None else '-'}")
        if task.file_id:
            typer.echo(f"文件 ID：{task.file_id}")
        if task.file_name:
            typer.echo(f"文件名：{task.file_name}")
        if task.message:
            typer.echo(f"消息：{task.message}")
        if task.updated:
            typer.echo(f"更新时间：{task.updated}")
        if task.subtasks:
            typer.echo(f"子任务：{len(task.subtasks)}")


@task_app.command("rm")
def task_rm(
    task_ids: Annotated[list[str], typer.Argument(help="任务 ID")],
    delete_files: Annotated[
        bool,
        typer.Option("--delete-files", help="同时删除关联文件"),
    ] = False,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """删除云下载任务。"""
    with common.command_errors():
        if not task_ids:
            raise ValueError("至少需要一个任务 ID")
        result = CloudTaskService(common.build_client(common.get_settings())).delete(
            task_ids, delete_files=delete_files
        )
        if json_output:
            typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
            return
        typer.secho(f"已删除任务：{len(task_ids)} 个", fg=typer.colors.GREEN)


@task_app.command("watch")
def task_watch(
    task_id: Annotated[str, typer.Argument(help="任务 ID")],
) -> None:
    """实时监控云下载任务。"""
    with common.command_errors():
        service = CloudTaskService(common.build_client(common.get_settings()))
        _watch_task(service, task_id)


def _watch_task(service: CloudTaskService, task_id: str) -> None:
    stream = service.watch(task_id)
    try:
        for event in stream:
            typer.echo(event.text, err=event.stream == "stderr")
        returncode = stream.wait()
        if returncode != 0:
            raise typer.Exit(code=returncode)
    except KeyboardInterrupt:
        stream.close()
        typer.secho("已停止监控", fg=typer.colors.YELLOW, err=True)
        raise typer.Exit(code=130) from None
    finally:
        stream.close()
