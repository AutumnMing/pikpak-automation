"""pikpak-automation 命令行入口."""

from __future__ import annotations

import contextlib
import json
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated, Literal, NoReturn

import typer

from ..adapters.pikpak.client import PikPakAuthenticationError, PikPakClient
from ..adapters.pikpak.executor import CommandExecutor, CommandExecutorError
from ..adapters.pikpak.models import AccountInfo
from ..core.config import Settings, get_settings
from ..core.logging import configure_logging
from ..services.auth import (
    AuthService,
    AuthStatus,
    LoginFlowError,
    LoginSessionView,
    LoginState,
)
from ..services.cloud_task_service import CloudTaskService
from ..services.file_service import FileService
from ..services.share_service import ShareService
from ..services.transfer_service import TransferService

app = typer.Typer(
    name="pk",
    help="PikPak 网盘自动化命令行。",
    no_args_is_help=True,
)

task_app = typer.Typer(
    name="task",
    help="云下载任务管理。",
    no_args_is_help=True,
)
app.add_typer(task_app, name="task")

share_app = typer.Typer(
    name="share",
    help="分享管理。",
    no_args_is_help=True,
)
app.add_typer(share_app, name="share")


def run() -> None:
    """命令行入口, 统一输出编码并初始化日志."""
    _configure_output()
    settings = get_settings()
    configure_logging(settings)
    app()


def _configure_output() -> None:
    for stream in (sys.stdout, sys.stderr):
        if stream.isatty():
            continue
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            with contextlib.suppress(OSError, ValueError):
                reconfigure(encoding="utf-8", errors="replace")


@app.callback()
def main() -> None:
    pass


@app.command()
def login(
    force: Annotated[
        bool,
        typer.Option("--force", help="已登录时也强制创建新会话"),
    ] = False,
    label: Annotated[
        str | None,
        typer.Option("--label", "-l", help="会话标签"),
    ] = None,
    scope: Annotated[
        list[str] | None,
        typer.Option("--scope", help="OAuth 权限范围，可重复传入"),
    ] = None,
) -> None:
    """通过设备码授权登录 PikPak。"""
    service = _build_auth_service(get_settings())
    try:
        view = service.start_login(label=label, scopes=scope, force=force)
        if view.state is LoginState.AUTHORIZED:
            _print_account(service, "已登录")
            return

        if view.state is not LoginState.PENDING:
            _fail(view)
        if not view.verification_uri:
            typer.secho("PikPak CLI 未返回授权地址", fg=typer.colors.RED, err=True)
            raise typer.Exit(code=1)

        typer.echo("请在浏览器中打开以下地址完成授权：")
        typer.echo(f"  {view.verification_uri}")
        if view.user_code:
            typer.echo(f"用户码：{view.user_code}")
        if view.expires_at is not None:
            typer.echo(f"有效期至：{view.expires_at.astimezone():%Y-%m-%d %H:%M:%S}")
        typer.echo("等待授权...")

        while view.state is LoginState.PENDING:
            _sleep(max(1.0, float(view.interval or 5)))
            view = service.poll_login()

        if view.state is LoginState.AUTHORIZED:
            _print_account(service, "登录成功")
            return
        _fail(view)
    except KeyboardInterrupt:
        service.cancel_login()
        typer.secho("已取消登录", fg=typer.colors.YELLOW, err=True)
        raise typer.Exit(code=130) from None
    except (CommandExecutorError, LoginFlowError) as exc:
        typer.secho(f"登录失败：{exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc


@app.command()
def status(
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """查看登录状态与账号信息。"""
    with _command_errors():
        info = _build_auth_service(get_settings()).get_status()
        if json_output:
            typer.echo(info.model_dump_json(indent=2))
        elif info.logged_in:
            _print_account_info(info)
        else:
            typer.secho("未登录，请运行 'pk login'", fg=typer.colors.YELLOW, err=True)
        if not info.logged_in:
            raise typer.Exit(code=1)


@app.command("ls")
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
    with _command_errors():
        page = FileService(_build_client(get_settings())).list_files(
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


@app.command()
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
    with _command_errors():
        result = TransferService(_build_client(get_settings())).upload(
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


@app.command()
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
    with _command_errors():
        paths = TransferService(_build_client(get_settings())).download(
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


@app.command()
def mkdir(
    name: Annotated[str, typer.Argument(help="文件夹名称")],
    parent_id: Annotated[str, typer.Option("-p", "--parent", help="父目录 ID")] = "",
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """创建文件夹。"""
    with _command_errors():
        result = FileService(_build_client(get_settings())).create_folder(name, parent_id=parent_id)
        if json_output:
            typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
            return
        typer.secho(f"已创建文件夹：{name}", fg=typer.colors.GREEN)


@app.command()
def mv(
    items: Annotated[
        list[str],
        typer.Argument(help="源 ID..., 最后一个是目标文件夹 ID"),
    ],
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """移动文件或文件夹。"""
    with _command_errors():
        source_ids, target_id = _split_ids_and_target(items)
        result = FileService(_build_client(get_settings())).move(source_ids, target_id)
        if json_output:
            typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
            return
        target = target_id or "根目录"
        typer.secho(f"已移动 {len(source_ids)} 项到 {target}", fg=typer.colors.GREEN)


@app.command()
def cp(
    items: Annotated[
        list[str],
        typer.Argument(help="源 ID..., 最后一个是目标文件夹 ID"),
    ],
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """复制文件或文件夹。"""
    with _command_errors():
        source_ids, target_id = _split_ids_and_target(items)
        result = FileService(_build_client(get_settings())).copy(source_ids, target_id)
        if json_output:
            typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
            return
        target = target_id or "根目录"
        typer.secho(f"已复制 {len(source_ids)} 项到 {target}", fg=typer.colors.GREEN)


@app.command()
def rm(
    file_ids: Annotated[list[str], typer.Argument(help="要删除的文件或文件夹 ID")],
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """把文件或文件夹移入回收站。"""
    with _command_errors():
        if not file_ids:
            raise ValueError("至少需要一个文件 ID")
        result = FileService(_build_client(get_settings())).delete(file_ids)
        if json_output:
            typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
            return
        typer.secho(f"已移入回收站：{len(file_ids)} 项", fg=typer.colors.GREEN)


@task_app.command("add")
def task_add(
    url: Annotated[str, typer.Argument(help="磁力或 HTTP/HTTPS 链接")],
    parent_id: Annotated[str, typer.Option("-p", "--parent", help="目标文件夹 ID")] = "",
    watch: Annotated[bool, typer.Option("-w", "--watch", help="创建后监控进度")] = False,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """添加云下载任务。"""
    with _command_errors():
        if json_output and watch:
            raise ValueError("--json 与 --watch 不能同时使用")
        service = CloudTaskService(_build_client(get_settings()))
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
    with _command_errors():
        page = CloudTaskService(_build_client(get_settings())).list_tasks(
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
    with _command_errors():
        task = CloudTaskService(_build_client(get_settings())).get(task_id)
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
    with _command_errors():
        if not task_ids:
            raise ValueError("至少需要一个任务 ID")
        result = CloudTaskService(_build_client(get_settings())).delete(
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
    with _command_errors():
        service = CloudTaskService(_build_client(get_settings()))
        _watch_task(service, task_id)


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
    with _command_errors():
        info = ShareService(_build_client(get_settings())).create(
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
    with _command_errors():
        page = ShareService(_build_client(get_settings())).list_shares(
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
    with _command_errors():
        info = ShareService(_build_client(get_settings())).get(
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
    with _command_errors():
        result = ShareService(_build_client(get_settings())).restore(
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
    with _command_errors():
        if not share_ids:
            raise ValueError("至少需要一个分享 ID")
        result = ShareService(_build_client(get_settings())).delete(share_ids)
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
    with _command_errors():
        page = ShareService(_build_client(get_settings())).history(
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


@contextlib.contextmanager
def _command_errors() -> Iterator[None]:
    try:
        yield
    except PikPakAuthenticationError as exc:
        typer.secho(f"错误：{exc}", fg=typer.colors.RED, err=True)
        typer.secho("请先运行 'pk login' 完成登录", fg=typer.colors.YELLOW, err=True)
        raise typer.Exit(code=1) from exc
    except (CommandExecutorError, LoginFlowError, OSError, ValueError) as exc:
        typer.secho(f"错误：{exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc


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


def _split_ids_and_target(items: list[str]) -> tuple[list[str], str]:
    if len(items) < 2:
        raise ValueError("至少需要一个源 ID 和一个目标文件夹 ID")
    return items[:-1], items[-1]


def _build_client(settings: Settings) -> PikPakClient:
    executor = CommandExecutor(executable=settings.pikpak_cli_path)
    return PikPakClient(executor, timeout=settings.pikpak_timeout)


def _build_auth_service(settings: Settings) -> AuthService:
    return AuthService(_build_client(settings))


def _print_account(service: AuthService, message: str) -> None:
    try:
        info = service.get_status()
    except CommandExecutorError:
        typer.secho(message, fg=typer.colors.GREEN)
        return
    typer.secho(f"{message}：{_account_label(info.account)}", fg=typer.colors.GREEN)


def _print_account_info(info: AuthStatus) -> None:
    account = info.account
    typer.secho(f"已登录：{_account_label(account)}", fg=typer.colors.GREEN)
    if account is None:
        return
    if account.email:
        typer.echo(f"邮箱：{account.email}")
    if account.user_id:
        typer.echo(f"用户 ID：{account.user_id}")


def _account_label(account: AccountInfo | None) -> str:
    if account is None:
        return "未知账号"
    return account.name or account.email or account.user_id or "未知账号"


def _fail(view: LoginSessionView) -> NoReturn:
    detail = view.error_message or "未知错误"
    if view.error_code:
        detail = f"{detail}（{view.error_code}）"
    typer.secho(f"登录未完成：{detail}", fg=typer.colors.RED, err=True)
    raise typer.Exit(code=1)


def _sleep(seconds: float) -> None:
    time.sleep(seconds)
