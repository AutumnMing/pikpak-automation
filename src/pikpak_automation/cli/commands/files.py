"""文件浏览、传输、搜索与目录操作命令."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Literal

import typer

from ...adapters.pikpak.models import FilePage
from ...services.file_service import FileKind, FileService, TreeNode, format_bytes
from ...services.transfer_service import TransferService
from .. import common
from ..browser import InteractiveBrowser


def _run_browser(
    target: str,
    *,
    limit: int,
    kind: FileKind | None,
    output: Path | None,
) -> None:
    client = common.build_client(common.get_settings())
    browser = InteractiveBrowser(
        FileService(client),
        TransferService(client),
        output_dir=output,
        limit=limit,
        kind=kind,
    )
    browser.run(target)


def browse(
    target: Annotated[str, typer.Argument(help="目录 ID 或 /路径，空表示根目录")] = "",
    limit: Annotated[int, typer.Option("-l", "--limit", help="每页数量")] = 20,
    kind: Annotated[
        Literal["file", "folder"] | None,
        typer.Option("--type", help="只看 file 或 folder"),
    ] = None,
    output: Annotated[
        Path | None,
        typer.Option("-o", "--output", help="下载保存目录，默认当前工作目录"),
    ] = None,
) -> None:
    """交互式浏览云端文件与目录。"""
    with common.command_errors():
        _run_browser(target, limit=limit, kind=kind, output=output)


def _format_next_page_command(
    resolved_id: str,
    next_token: str,
    *,
    limit: int | None = None,
    kind: FileKind | None = None,
    short: bool = False,
) -> str:
    parts = ["pk", "file", "ls"]
    if resolved_id:
        parts.append(resolved_id)
    parts.extend(["-t", f'"{next_token}"'])
    if limit is not None:
        parts.extend(["-l", str(limit)])
    if kind is not None:
        parts.extend(["--type", kind])
    if short:
        parts.append("--short")
    return " ".join(parts)


def list_files(
    folder_id: Annotated[str, typer.Argument(help="目录 ID 或 /路径，空表示根目录")] = "",
    limit: Annotated[
        int | None,
        typer.Option("-l", "--limit", help="每页数量（非交互默认 100，交互默认 20）"),
    ] = None,
    token: Annotated[str | None, typer.Option("-t", "--token", help="翻页令牌")] = None,
    kind: Annotated[
        Literal["file", "folder"] | None,
        typer.Option("--type", help="只看 file 或 folder"),
    ] = None,
    short: Annotated[bool, typer.Option("--short", help="精简输出（隐藏 ID）")] = False,
    id_only: Annotated[bool, typer.Option("--id-only", help="仅输出条目 ID")] = False,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
    fetch_all: Annotated[
        bool,
        typer.Option("-a", "--all", help="自动翻页拉取全部条目"),
    ] = False,
    interactive: Annotated[
        bool,
        typer.Option("-i", "--interactive", help="进入交互式网盘浏览器"),
    ] = False,
    output: Annotated[
        Path | None,
        typer.Option("-o", "--output", help="交互模式下载保存目录"),
    ] = None,
) -> None:
    """列出目录内容。"""
    with common.command_errors():
        if interactive:
            if json_output:
                raise ValueError("--interactive 与 --json 不能同时使用")
            if fetch_all:
                raise ValueError("--interactive 与 --all 不能同时使用")
            _run_browser(
                folder_id,
                limit=limit if limit is not None else 20,
                kind=kind,
                output=output,
            )
            return
        if fetch_all and token:
            raise ValueError("--all 与 --token 不能同时使用")
        if short and id_only:
            raise ValueError("--short 与 --id-only 不能同时使用")
        effective_limit = limit if limit is not None else 100
        service = FileService(common.build_client(common.get_settings()))
        resolved_id = service.resolve_target(folder_id, kind="folder")
        if fetch_all:
            items = list(
                service.iter_files(
                    resolved_id,
                    kind=kind,
                    page_size=effective_limit,
                )
            )
            next_page_token: str | None = None
            if json_output:
                typer.echo(FilePage(files=items, next_page_token=None).model_dump_json(indent=2))
                return
        else:
            page = service.list_files(
                resolved_id,
                limit=effective_limit,
                token=token,
                kind=kind,
            )
            if json_output:
                typer.echo(page.model_dump_json(indent=2))
                return
            items = page.files
            next_page_token = page.next_page_token

        if not items:
            if not id_only:
                typer.echo("目录为空")
            return
        for item in items:
            if id_only:
                typer.echo(item.id)
            elif short:
                typer.echo(f"{item.kind or '-':<7} {item.size or '-':>10}  {item.name}")
            else:
                typer.echo(f"{item.kind or '-':<7} {item.size or '-':>10}  {item.id}  {item.name}")
        if next_page_token and not id_only:
            next_cmd = _format_next_page_command(
                resolved_id,
                next_page_token,
                limit=limit,
                kind=kind,
                short=short,
            )
            typer.echo(f"\n下一页令牌：{next_page_token}")
            typer.echo(f"下一页命令：{next_cmd}")
            typer.echo("提示：可使用 -i 进入交互式浏览，或使用 -a 一次拉取全部")


def find(
    query: Annotated[str, typer.Argument(help="名称关键字或通配符（支持 * 和 ?）")],
    in_path: Annotated[
        str,
        typer.Option("--in", help="起始目录 ID 或 /路径，默认根目录"),
    ] = "",
    kind: Annotated[
        Literal["file", "folder"] | None,
        typer.Option("--type", help="只看 file 或 folder"),
    ] = None,
    max_depth: Annotated[
        int | None,
        typer.Option("--max-depth", min=0, help="最大递归深度，0 表示只搜当前目录"),
    ] = None,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """递归搜索云端文件与目录。"""
    with common.command_errors():
        service = FileService(common.build_client(common.get_settings()))
        start_id = service.resolve_target(in_path, kind="folder")
        base_path = in_path if in_path.startswith("/") else "/"
        hits = service.find(
            query,
            parent_id=start_id,
            base_path=base_path,
            kind=kind,
            max_depth=max_depth,
        )
        if json_output:
            typer.echo(
                json.dumps(
                    [hit.model_dump(mode="json") for hit in hits],
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return
        if not hits:
            typer.echo("未找到匹配项")
            return
        for hit in hits:
            item = hit.file
            typer.echo(f"{item.kind or '-':<7} {item.size or '-':>10}  {item.id}  {hit.path}")


def upload(
    path: Annotated[Path, typer.Argument(help="本地文件或目录")],
    parent_id: Annotated[str, typer.Option("-p", "--parent", help="目标文件夹 ID 或 /路径")] = "",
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
        client = common.build_client(common.get_settings())
        resolved_parent = (
            FileService(client).resolve_target(parent_id, kind="folder")
            if parent_id.startswith("/")
            else parent_id
        )
        result = TransferService(client).upload(
            path,
            parent_id=resolved_parent,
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
    file_ids: Annotated[list[str], typer.Argument(help="文件 ID 或 /路径，可传多个")],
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
        client = common.build_client(common.get_settings())
        resolved_ids = _resolve_items(FileService(client), file_ids)
        paths = TransferService(client).download(
            resolved_ids,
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
    name: Annotated[str, typer.Argument(help="文件夹名称（配合 --parents 时传 /路径）")],
    parent_id: Annotated[str, typer.Option("-p", "--parent", help="父目录 ID 或 /路径")] = "",
    parents: Annotated[
        bool,
        typer.Option("--parents", help="按 /路径 逐级创建不存在的目录"),
    ] = False,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """创建文件夹。"""
    with common.command_errors():
        service = FileService(common.build_client(common.get_settings()))
        if parents:
            folder_id = service.ensure_folder_path(name)
            if json_output:
                typer.echo(
                    json.dumps({"id": folder_id, "path": name}, ensure_ascii=False, indent=2)
                )
                return
            typer.secho(f"已确保目录存在：{name} ({folder_id or '根目录'})", fg=typer.colors.GREEN)
            return

        resolved_parent = service.resolve_target(parent_id, kind="folder")
        result = service.create_folder(name, parent_id=resolved_parent)
        if json_output:
            typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
            return
        typer.secho(f"已创建文件夹：{name}", fg=typer.colors.GREEN)


def mv(
    items: Annotated[
        list[str],
        typer.Argument(help="源 ID 或 /路径..., 最后一个是目标文件夹 ID 或 /路径"),
    ],
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """移动文件或文件夹。"""
    with common.command_errors():
        source_items, raw_target = _split_ids_and_target(items)
        service = FileService(common.build_client(common.get_settings()))
        source_ids = _resolve_items(service, source_items)
        target_id = service.resolve_target(raw_target, kind="folder")
        result = service.move(source_ids, target_id)
        if json_output:
            typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
            return
        target = raw_target if raw_target.startswith("/") else (target_id or "根目录")
        typer.secho(f"已移动 {len(source_ids)} 项到 {target}", fg=typer.colors.GREEN)


def cp(
    items: Annotated[
        list[str],
        typer.Argument(help="源 ID 或 /路径..., 最后一个是目标文件夹 ID 或 /路径"),
    ],
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """复制文件或文件夹。"""
    with common.command_errors():
        source_items, raw_target = _split_ids_and_target(items)
        service = FileService(common.build_client(common.get_settings()))
        source_ids = _resolve_items(service, source_items)
        target_id = service.resolve_target(raw_target, kind="folder")
        result = service.copy(source_ids, target_id)
        if json_output:
            typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
            return
        target = raw_target if raw_target.startswith("/") else (target_id or "根目录")
        typer.secho(f"已复制 {len(source_ids)} 项到 {target}", fg=typer.colors.GREEN)


def rm(
    file_ids: Annotated[list[str], typer.Argument(help="要删除的文件或文件夹 ID 或 /路径")],
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """把文件或文件夹移入回收站。"""
    with common.command_errors():
        if not file_ids:
            raise ValueError("至少需要一个文件 ID")
        service = FileService(common.build_client(common.get_settings()))
        resolved_ids = _resolve_items(service, file_ids)
        result = service.delete(resolved_ids)
        if json_output:
            typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
            return
        typer.secho(f"已移入回收站：{len(resolved_ids)} 项", fg=typer.colors.GREEN)


def tree(
    folder_id: Annotated[str, typer.Argument(help="目录 ID 或 /路径，空表示根目录")] = "",
    depth: Annotated[int, typer.Option("--depth", min=0, help="最大展示深度")] = 2,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """树状展示云端目录结构。"""
    with common.command_errors():
        service = FileService(common.build_client(common.get_settings()))
        resolved_id = service.resolve_target(folder_id, kind="folder")
        nodes = service.tree(resolved_id, max_depth=depth)
        if json_output:
            typer.echo(
                json.dumps(
                    [node.model_dump(mode="json") for node in nodes],
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return
        typer.echo(folder_id or "/")
        if not nodes:
            typer.echo("└── (空)")
            return
        _print_tree(nodes)


def du(
    folder_id: Annotated[str, typer.Argument(help="目录 ID 或 /路径，空表示根目录")] = "",
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """统计云端目录文件数与总大小。"""
    with common.command_errors():
        service = FileService(common.build_client(common.get_settings()))
        resolved_id = service.resolve_target(folder_id, kind="folder")
        usage = service.du(resolved_id)
        if json_output:
            typer.echo(usage.model_dump_json(indent=2))
            return
        typer.echo(f"目录：{folder_id or '/'}")
        typer.echo(f"文件：{usage.files} 个，子目录：{usage.folders} 个")
        typer.echo(f"总大小：{format_bytes(usage.total_bytes)} ({usage.total_bytes} B)")


def sync(
    local_dir: Annotated[Path, typer.Argument(help="本地源目录")],
    remote_target: Annotated[str, typer.Argument(help="云端目标目录 ID 或 /路径")] = "",
    dry_run: Annotated[bool, typer.Option("--dry-run", help="仅预览变更，不实际上传")] = False,
    parallel: Annotated[int, typer.Option("--parallel", help="并发分片数")] = 3,
    part_size: Annotated[
        str | None,
        typer.Option("--part-size", help="分片大小，例如 8MB"),
    ] = None,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """增量同步本地目录到云端（按名称与大小跳过已存在文件）。"""
    with common.command_errors():
        result = TransferService(common.build_client(common.get_settings())).sync(
            local_dir,
            remote_target,
            dry_run=dry_run,
            parallel=parallel,
            part_size=part_size,
        )
        if json_output:
            typer.echo(result.model_dump_json(indent=2))
        else:
            verb = "待上传" if dry_run else "已上传"
            typer.secho(
                f"同步完成：{verb} {len(result.uploaded)}，跳过 {len(result.skipped)}，"
                f"失败 {len(result.failed)}",
                fg=typer.colors.GREEN if not result.failed else typer.colors.YELLOW,
            )
            for item in result.uploaded:
                typer.echo(f"  + {item}")
            for err in result.failed:
                typer.secho(f"  ! {err['path']}: {err['error']}", fg=typer.colors.RED, err=True)
        if result.failed:
            raise typer.Exit(code=1)


def get(
    target: Annotated[str, typer.Argument(help="文件或文件夹 ID 或 /路径")],
    url_type: Annotated[
        Literal["download", "play", "all"] | None,
        typer.Option("--url-type", help="附带链接类型：download / play / all"),
    ] = None,
    raw: Annotated[
        bool,
        typer.Option("--raw", help="获取原始 API 详情（含来源链接 params.url、媒体信息等）"),
    ] = False,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """查看文件或文件夹详情。"""
    with common.command_errors():
        service = FileService(common.build_client(common.get_settings()))
        resolved_id = service.resolve_target(target)
        item = service.get_file(resolved_id, url_type=url_type, raw=raw)
        if json_output:
            typer.echo(item.model_dump_json(indent=2))
            return

        created = item.created or getattr(item, "created_time", None) or "-"
        modified = item.modified or getattr(item, "modified_time", None) or "-"
        typer.echo(f"名称：{item.name}")
        typer.echo(f"ID：{item.id}")
        typer.echo(f"类型：{item.kind or '-'}")
        typer.echo(f"大小：{item.size or '-'}")
        if item.parent_id is not None:
            typer.echo(f"父目录 ID：{item.parent_id or '根目录'}")
        typer.echo(f"创建时间：{created}")
        typer.echo(f"修改时间：{modified}")
        if item.mime_type:
            typer.echo(f"MIME：{item.mime_type}")
        if item.hash:
            typer.echo(f"哈希：{item.hash}")
        if item.phase:
            typer.echo(f"状态：{item.phase}")

        params = getattr(item, "params", None)
        if isinstance(params, dict):
            if params.get("url"):
                typer.echo(f"来源链接：{params['url']}")
            if params.get("task_id"):
                typer.echo(f"来源任务 ID：{params['task_id']}")
            if params.get("duration"):
                typer.echo(f"时长：{params['duration']}s")
            if params.get("width") and params.get("height"):
                typer.echo(f"分辨率：{params['width']}x{params['height']}")

        if item.download_url:
            typer.echo(f"下载地址：{item.download_url}")
        if item.play_url:
            res = f" ({item.play_resolution})" if item.play_resolution else ""
            typer.echo(f"播放地址{res}：{item.play_url}")


def rename(
    target: Annotated[str, typer.Argument(help="要重命名的文件或文件夹 ID 或 /路径")],
    new_name: Annotated[str, typer.Argument(help="新名称")],
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """重命名文件或文件夹。"""
    with common.command_errors():
        service = FileService(common.build_client(common.get_settings()))
        resolved_id = service.resolve_target(target)
        result = service.rename(resolved_id, new_name)
        if json_output:
            typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
            return
        typer.secho(f"已重命名为：{new_name}", fg=typer.colors.GREEN)


def register(app: typer.Typer) -> None:
    """注册文件与传输命令到根 Typer 应用."""
    app.command("ls")(list_files)
    app.command()(browse)
    app.command()(get)
    app.command()(find)
    app.command()(tree)
    app.command()(du)
    app.command()(sync)
    app.command()(upload)
    app.command()(download)
    app.command()(mkdir)
    app.command()(mv)
    app.command()(cp)
    app.command()(rename)
    app.command()(rm)


def _print_tree(nodes: list[TreeNode], prefix: str = "") -> None:
    for idx, node in enumerate(nodes):
        is_last = idx == len(nodes) - 1
        connector = "└── " if is_last else "├── "
        suffix = "/" if node.file.kind == "folder" else ""
        typer.echo(f"{prefix}{connector}{node.file.name}{suffix}")
        if node.children:
            child_prefix = f"{prefix}{'    ' if is_last else '│   '}"
            _print_tree(node.children, child_prefix)


def _resolve_items(service: FileService, items: list[str]) -> list[str]:
    resolved: list[str] = []
    for item in items:
        if item.startswith("/"):
            resolved.extend(service.resolve_glob(item))
        else:
            resolved.append(item)
    return resolved


def _split_ids_and_target(items: list[str]) -> tuple[list[str], str]:
    if len(items) < 2:
        raise ValueError("至少需要一个源 ID 和一个目标文件夹 ID")
    return items[:-1], items[-1]
