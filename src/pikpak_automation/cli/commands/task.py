"""云下载任务子命令."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Annotated

import typer

from ...services.cloud_task_service import CloudTaskService
from ...services.library_service import AddOutcome, LibraryService, parse_import_lines
from ...tasks import JobKind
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
    to: Annotated[
        str | None,
        typer.Option("--to", help="目标云端目录路径（不存在则自动创建），如 /YouTube/某UP主"),
    ] = None,
    skip_existing: Annotated[
        bool,
        typer.Option(
            "--skip-existing", help="本地索引中已有相同来源链接时跳过（需先 catalog sync）"
        ),
    ] = False,
    watch: Annotated[bool, typer.Option("-w", "--watch", help="创建后监控进度")] = False,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """添加云下载任务。"""
    with common.command_errors():
        if json_output and watch:
            raise ValueError("--json 与 --watch 不能同时使用")
        if to and parent_id:
            raise ValueError("--to 与 -p/--parent 不能同时使用")
        client = common.build_client(common.get_settings())
        service = CloudTaskService(client)
        if to or skip_existing:
            outcome = _add_via_library(client, url, to=to, skip_existing=skip_existing)
            if json_output:
                typer.echo(json.dumps(outcome.to_dict(), ensure_ascii=False, indent=2))
                return
            if outcome.status == "skipped":
                typer.secho(
                    f"已跳过（索引中已存在）：{', '.join(outcome.existing)}",
                    fg=typer.colors.YELLOW,
                )
                return
            result = {"task_id": outcome.task_id, "file_name": outcome.file_name}
            if outcome.folder:
                typer.echo(f"目标目录：{outcome.folder}")
        else:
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


@task_app.command("import")
def task_import(
    file: Annotated[Path, typer.Argument(help="链接清单文件，每行 `链接[ 作者]`，# 开头为注释")],
    root: Annotated[
        str | None,
        typer.Option("--root", help="平台根目录，如 /Pornhub；目标为 <root>/<作者>"),
    ] = None,
    author: Annotated[
        str | None,
        typer.Option("--author", help="清单中未写作者的链接使用的默认作者目录"),
    ] = None,
    skip_existing: Annotated[
        bool,
        typer.Option("--skip-existing/--no-skip-existing", help="跳过本地索引中已有的来源链接"),
    ] = True,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="只解析并展示，不提交")] = False,
    as_job: Annotated[
        bool,
        typer.Option("--job", help="作为异步任务提交（由 pk server worker 执行，支持取消/重试）"),
    ] = False,
    max_attempts: Annotated[int, typer.Option("--max-attempts", help="--job 最大尝试次数")] = 3,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """批量导入链接到作者目录（目录自动创建，可按索引去重）。"""
    with common.command_errors():
        if not file.is_file():
            raise ValueError(f"清单文件不存在：{file}")
        items = parse_import_lines(
            file.read_text(encoding="utf-8-sig"), root=root, default_author=author
        )
        if not items:
            raise ValueError("清单中没有有效链接")

        if dry_run:
            if json_output:
                typer.echo(
                    json.dumps(
                        [{"url": u, "to": t} for u, t in items], ensure_ascii=False, indent=2
                    )
                )
            else:
                typer.echo(f"共 {len(items)} 条（dry-run，未提交）：")
                for url, to in items:
                    typer.echo(f"  {to or '/'}  <-  {url}")
            return

        profile = common.get_active_profile()
        if as_job:
            from .jobs import _print_submitted_job, _submit_job

            payload = {
                "items": [{"url": u, "to": t} for u, t in items],
                "skip_existing": skip_existing,
            }
            if profile is not None:
                payload["profile"] = profile
            info = asyncio.run(
                _submit_job(common.get_settings(), JobKind.TASK_IMPORT.value, payload, max_attempts)
            )
            _print_submitted_job(info, json_output)
            return

        settings = common.get_settings()
        client = common.build_client(settings)

        async def _run() -> list[AddOutcome]:
            if skip_existing:
                async with common.catalog_repository(settings) as repo:
                    return await LibraryService(
                        client, repo, profile=profile or "default"
                    ).add_many(items, skip_existing=True)
            return await LibraryService(client, profile=profile or "default").add_many(
                items, skip_existing=False
            )

        outcomes = asyncio.run(_run())
        if json_output:
            typer.echo(json.dumps([o.to_dict() for o in outcomes], ensure_ascii=False, indent=2))
        else:
            for o in outcomes:
                mark = {"added": "+", "skipped": "=", "failed": "!"}[o.status]
                extra = o.error or (", ".join(o.existing) if o.existing else (o.folder or ""))
                typer.echo(f"[{mark}] {o.url}  {extra}")
            added = sum(o.status == "added" for o in outcomes)
            skipped = sum(o.status == "skipped" for o in outcomes)
            failed = sum(o.status == "failed" for o in outcomes)
            typer.echo(f"完成：新增 {added}，跳过 {skipped}，失败 {failed}")
        if any(o.status == "failed" for o in outcomes):
            raise typer.Exit(code=1)


def _add_via_library(client, url: str, *, to: str | None, skip_existing: bool) -> AddOutcome:
    settings = common.get_settings()
    profile = common.get_active_profile() or "default"

    async def _run() -> AddOutcome:
        if skip_existing:
            async with common.catalog_repository(settings) as repo:
                return await LibraryService(client, repo, profile=profile).add(
                    url, to=to, skip_existing=True
                )
        return await LibraryService(client, profile=profile).add(url, to=to)

    return asyncio.run(_run())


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
