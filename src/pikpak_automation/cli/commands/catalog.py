"""云端文件本地索引库命令."""

from __future__ import annotations

import asyncio
import csv
import json
from dataclasses import asdict
from pathlib import Path
from typing import Annotated, Any, Literal

import typer

from ...services.catalog_service import CatalogService, CatalogSyncResult, CatalogTreeNode
from ...services.file_service import format_bytes, parse_size_bytes
from ...storage.catalog_repository import CatalogRecord
from .. import common

catalog_app = typer.Typer(
    name="catalog",
    help="云端文件本地索引库（同步、搜索与查重）。",
    no_args_is_help=True,
)


@catalog_app.command("sync")
def catalog_sync(
    target: Annotated[str, typer.Argument(help="起始目录 ID 或 /路径，空表示全盘")] = "",
    page_size: Annotated[
        int,
        typer.Option("--page-size", min=10, max=1000, help="每次拉取条数"),
    ] = 500,
    delay: Annotated[
        float,
        typer.Option("--delay", min=0.0, help="翻页与目录切换间隔秒数（限流保护）"),
    ] = 0.0,
    resume: Annotated[
        bool,
        typer.Option("--resume", help="断点续传：跳过上次失败同步中已扫描的目录"),
    ] = False,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """将云端文件元数据同步到本地 SQLite 数据库。"""
    with common.command_errors():
        settings = common.get_settings()
        profile = common.get_active_profile() or "default"
        client = common.build_client(settings)

        async def _run() -> CatalogSyncResult:
            async with common.catalog_repository(settings) as repo:
                service = CatalogService(repo, client)
                return await service.sync(
                    target,
                    profile=profile,
                    page_size=page_size,
                    delay_seconds=delay,
                    resume=resume,
                )

        result = asyncio.run(_run())
        if json_output:
            typer.echo(json.dumps(asdict(result), ensure_ascii=False, indent=2))
            return
        typer.secho(
            f"索引同步完成（{result.root_path}）：文件 {result.scanned_files}，"
            f"目录 {result.scanned_folders}，标记移除 {result.marked_trashed}",
            fg=typer.colors.GREEN,
        )


@catalog_app.command("search")
def catalog_search(
    query: Annotated[str, typer.Argument(help="名称、路径或来源链接关键字")],
    kind: Annotated[
        Literal["file", "folder"] | None,
        typer.Option("--type", help="只看 file 或 folder"),
    ] = None,
    source_type: Annotated[
        Literal["url", "magnet", "share", "upload"] | None,
        typer.Option("--source-type", help="按来源过滤：url / magnet / share / upload"),
    ] = None,
    under: Annotated[
        str | None,
        typer.Option("--under", help="只在该云端目录之下搜索，如 /YouTube/某UP主"),
    ] = None,
    min_size: Annotated[
        str | None,
        typer.Option("--min-size", help="最小文件大小，例如 500MB / 1GB"),
    ] = None,
    min_duration: Annotated[
        int | None,
        typer.Option("--min-duration", min=0, help="最小时长（秒）"),
    ] = None,
    min_height: Annotated[
        int | None,
        typer.Option("--min-height", min=0, help="最小视频高度（如 1080）"),
    ] = None,
    include_trashed: Annotated[
        bool,
        typer.Option("--trashed", help="包含已标记移除的记录"),
    ] = False,
    limit: Annotated[int, typer.Option("-l", "--limit", min=1, help="最多返回条数")] = 50,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """在本地索引库中搜索文件或来源链接。"""
    with common.command_errors():
        settings = common.get_settings()
        profile = common.get_active_profile() or "default"
        min_size_bytes = parse_size_bytes(min_size) if min_size else None

        async def _run() -> list[CatalogRecord]:
            async with common.catalog_repository(settings) as repo:
                return await CatalogService(repo).search(
                    query,
                    profile=profile,
                    kind=kind,
                    source_type=source_type,
                    under=under,
                    min_size_bytes=min_size_bytes,
                    min_duration=min_duration,
                    min_height=min_height,
                    include_trashed=include_trashed,
                    limit=limit,
                )

        items = asyncio.run(_run())
        if json_output:
            typer.echo(
                json.dumps(
                    [_serialize_file(item) for item in items],
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return
        if not items:
            typer.echo("未找到匹配记录")
            return
        for item in items:
            size_text = "-" if item.kind == "folder" else format_bytes(item.size_bytes)
            extra = f"  [{item.source_url}]" if item.source_url else ""
            typer.echo(f"{item.kind:<6} {size_text:>10}  {item.id}  {item.path}{extra}")


@catalog_app.command("check-url")
def catalog_check_url(
    url: Annotated[str, typer.Argument(help="要检查的资源来源链接")],
    include_trashed: Annotated[
        bool,
        typer.Option("--trashed", help="包含已标记移除的记录"),
    ] = False,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """检查指定来源链接是否已存在于本地索引库。"""
    with common.command_errors():
        settings = common.get_settings()
        profile = common.get_active_profile() or "default"

        async def _run() -> list[CatalogRecord]:
            async with common.catalog_repository(settings) as repo:
                return await CatalogService(repo).check_url(
                    url,
                    profile=profile,
                    include_trashed=include_trashed,
                )

        items = asyncio.run(_run())
        if json_output:
            typer.echo(
                json.dumps(
                    {
                        "exists": bool(items),
                        "matches": [_serialize_file(item) for item in items],
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return
        if not items:
            typer.echo("未在本地索引库中找到该链接")
            return
        typer.secho(f"已存在 {len(items)} 条匹配记录：", fg=typer.colors.GREEN)
        for item in items:
            typer.echo(f"  {item.id}  {item.path} ({format_bytes(item.size_bytes)})")


@catalog_app.command("dupes")
def catalog_dupes(
    by: Annotated[
        Literal["hash", "source_url"],
        typer.Option("--by", help="查重维度：hash 或 source_url"),
    ] = "hash",
    under: Annotated[
        str | None,
        typer.Option("--under", help="只在该云端目录之下查重，如 /Pornhub"),
    ] = None,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """在本地索引库中查找重复文件。"""
    with common.command_errors():
        settings = common.get_settings()
        profile = common.get_active_profile() or "default"

        async def _run() -> dict[str, list[CatalogRecord]]:
            async with common.catalog_repository(settings) as repo:
                return await CatalogService(repo).find_duplicates(
                    by=by, profile=profile, under=under
                )

        groups = asyncio.run(_run())
        if json_output:
            payload = {
                key: [_serialize_file(item) for item in files] for key, files in groups.items()
            }
            typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))
            return
        if not groups:
            typer.echo("未发现重复文件")
            return
        typer.echo(f"共发现 {len(groups)} 组重复文件（按 {by}）：")
        for key, files in groups.items():
            typer.echo(f"\n[{key}] ({len(files)} 个)")
            for item in files:
                typer.echo(f"  {item.id}  {format_bytes(item.size_bytes):>10}  {item.path}")


def _print_folder_stats(settings, profile, *, roots, depth, sort, top, json_output) -> None:
    async def _run():
        out = {}
        async with common.catalog_repository(settings) as repo:
            service = CatalogService(repo)
            for root in roots:
                out[root] = await service.folder_stats(
                    root, depth=depth, sort=sort, top=top, profile=profile
                )
        return out

    result = asyncio.run(_run())
    if json_output:
        payload = {
            root: [
                {
                    "path": f.path,
                    "name": f.name,
                    "files": f.files,
                    "total_bytes": f.total_bytes,
                    "last_modified": f.last_modified.isoformat() if f.last_modified else None,
                }
                for f in items
            ]
            for root, items in result.items()
        }
        typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))
        return
    for root, items in result.items():
        total_files = sum(f.files for f in items)
        total_bytes = sum(f.total_bytes for f in items)
        typer.echo(
            f"{root}：{len(items)} 个目录，{total_files} 个文件，{format_bytes(total_bytes)}"
        )
        for f in items:
            label = "(直属文件)" if f.path == root and len(items) > 1 else f.name
            modified = f.last_modified.strftime("%Y-%m-%d") if f.last_modified else "-"
            typer.echo(f"  {f.files:>6} 个  {format_bytes(f.total_bytes):>10}  {modified}  {label}")
        if not items:
            typer.echo("  （无数据，请先执行 pk catalog sync）")


@catalog_app.command("cleanup")
def catalog_cleanup(
    under: Annotated[
        str | None,
        typer.Option("--under", help="限定云端目录，如 /Pornhub/某模特"),
    ] = None,
    min_height: Annotated[
        int | None,
        typer.Option("--min-height", min=1, help="找出视频高度低于该值的文件（如 720）"),
    ] = None,
    min_duration: Annotated[
        int | None,
        typer.Option("--min-duration", min=1, help="找出时长低于该秒数的文件"),
    ] = None,
    empty_folders: Annotated[
        bool, typer.Option("--empty-folders", help="找出空文件夹（需先完整 catalog sync）")
    ] = False,
    dupes: Annotated[
        bool, typer.Option("--dupes", help="按 hash 找重复文件，每组保留最早的一份")
    ] = False,
    apply: Annotated[
        bool, typer.Option("--apply", help="将候选项移入云端回收站（可恢复），默认只出报告")
    ] = False,
    yes: Annotated[bool, typer.Option("-y", "--yes", help="--apply 时跳过确认")] = False,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """清理候选报告：低清晰度/过短/重复/空文件夹（默认只读，--apply 才移入回收站）。"""
    with common.command_errors():
        settings = common.get_settings()
        profile = common.get_active_profile() or "default"

        async def _run():
            async with common.catalog_repository(settings) as repo:
                return await CatalogService(repo).cleanup_report(
                    under=under,
                    min_height=min_height,
                    min_duration=min_duration,
                    empty_folders=empty_folders,
                    dupes=dupes,
                    profile=profile,
                )

        report = asyncio.run(_run())
        removable = report.removable_records()
        if json_output and not apply:
            typer.echo(
                json.dumps(
                    {
                        "low_res": [_serialize_file(i) for i in report.low_res],
                        "short": [_serialize_file(i) for i in report.short],
                        "empty_folders": [_serialize_file(i) for i in report.empty_folders],
                        "duplicates": [
                            {
                                "keep": _serialize_file(keep),
                                "remove": [_serialize_file(i) for i in extras],
                            }
                            for keep, extras in report.duplicates
                        ],
                        "removable_count": len(removable),
                        "removable_bytes": sum(i.size_bytes for i in removable),
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return

        def _section(title: str, items: list[CatalogRecord]) -> None:
            if not items:
                return
            typer.echo(
                f"\n{title}：{len(items)} 项，{format_bytes(sum(i.size_bytes for i in items))}"
            )
            for item in items:
                typer.echo(f"  {item.id}  {format_bytes(item.size_bytes):>10}  {item.path}")

        _section(f"高度 < {min_height}", report.low_res)
        _section(f"时长 < {min_duration}s", report.short)
        _section("空文件夹", report.empty_folders)
        if report.duplicates:
            typer.echo(f"\n重复文件：{len(report.duplicates)} 组")
            for keep, extras in report.duplicates:
                typer.echo(f"  保留 {keep.path}")
                for item in extras:
                    typer.echo(f"  删除 {item.id}  {item.path}")
        typer.echo(
            f"\n合计建议移入回收站：{len(removable)} 项，"
            f"{format_bytes(sum(i.size_bytes for i in removable))}"
        )
        if not apply:
            if removable:
                typer.echo("（仅报告，未做任何修改；加 --apply 才会执行）")
            return
        if not removable:
            return
        if not yes and not typer.confirm(f"确认将以上 {len(removable)} 项移入回收站？"):
            typer.echo("已取消")
            return
        from ...services.file_service import FileService

        service = FileService(common.build_client(settings))
        ids = [i.id for i in removable]
        for start in range(0, len(ids), 50):
            service.delete(ids[start : start + 50])
        typer.secho(
            f"已移入回收站：{len(ids)} 项（可用 pk file trash restore 恢复）；请重新 pk catalog sync 刷新索引",
            fg=typer.colors.GREEN,
        )


@catalog_app.command("stats")
def catalog_stats(
    by_folder: Annotated[
        bool,
        typer.Option("--by-folder", help="按子目录（如作者/模特文件夹）汇总文件数与大小"),
    ] = False,
    under: Annotated[
        str | None,
        typer.Option("--under", help="--by-folder 的统计根目录；缺省用 library_roots 或 /"),
    ] = None,
    depth: Annotated[
        int,
        typer.Option("--depth", min=1, help="--by-folder 的目录层级，1 为根目录下一级"),
    ] = 1,
    sort: Annotated[
        Literal["size", "count", "name", "recent"],
        typer.Option("--sort", help="--by-folder 排序：size / count / name / recent"),
    ] = "size",
    top: Annotated[
        int | None,
        typer.Option("--top", min=1, help="--by-folder 只显示前 N 项"),
    ] = None,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """查看本地索引库统计信息。"""
    with common.command_errors():
        settings = common.get_settings()
        profile = common.get_active_profile() or "default"
        if by_folder:
            _print_folder_stats(
                settings,
                profile,
                roots=[under] if under else (list(settings.library_roots) or ["/"]),
                depth=depth,
                sort=sort,
                top=top,
                json_output=json_output,
            )
            return

        async def _run():
            async with common.catalog_repository(settings) as repo:
                return await CatalogService(repo).get_stats(profile=profile)

        stats = asyncio.run(_run())
        last_sync_data = (
            {
                "id": stats.last_sync.id,
                "root_path": stats.last_sync.root_path,
                "scanned_files": stats.last_sync.scanned_files,
                "scanned_folders": stats.last_sync.scanned_folders,
                "marked_trashed": stats.last_sync.marked_trashed,
                "finished_at": (
                    stats.last_sync.finished_at.isoformat() if stats.last_sync.finished_at else None
                ),
            }
            if stats.last_sync is not None
            else None
        )
        if json_output:
            typer.echo(
                json.dumps(
                    {
                        "profile": stats.profile,
                        "files": stats.files,
                        "folders": stats.folders,
                        "trashed": stats.trashed,
                        "total_bytes": stats.total_bytes,
                        "by_source_type": stats.by_source_type,
                        "last_sync": last_sync_data,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return

        typer.echo(f"Profile：{stats.profile}")
        typer.echo(f"活跃文件：{stats.files} 个，目录：{stats.folders} 个")
        typer.echo(f"总大小：{format_bytes(stats.total_bytes)} ({stats.total_bytes} B)")
        if stats.by_source_type:
            breakdown = ", ".join(f"{k}:{v}" for k, v in sorted(stats.by_source_type.items()))
            typer.echo(f"来源分布：{breakdown}")
        typer.echo(f"已标记移除：{stats.trashed} 项")
        if stats.last_sync and stats.last_sync.finished_at:
            typer.echo(
                f"最近同步：{stats.last_sync.finished_at.isoformat()} ({stats.last_sync.root_path})"
            )
        else:
            typer.echo("最近同步：尚未完成同步")


@catalog_app.command("show")
def catalog_show(
    target: Annotated[str, typer.Argument(help="文件或目录 ID 或 /路径")],
    raw: Annotated[
        bool,
        typer.Option("--raw", help="输出数据库中保存的完整 raw_data JSON"),
    ] = False,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """从本地索引库秒查单条文件/目录详情（无需联网）。"""
    with common.command_errors():
        settings = common.get_settings()
        profile = common.get_active_profile() or "default"

        async def _run() -> CatalogRecord | None:
            async with common.catalog_repository(settings) as repo:
                return await CatalogService(repo).get_entry(target, profile=profile)

        item = asyncio.run(_run())
        if item is None:
            raise ValueError(f"本地索引库中未找到：{target}")
        if raw:
            typer.echo(json.dumps(item.raw_data, ensure_ascii=False, indent=2))
            return
        if json_output:
            typer.echo(json.dumps(_serialize_file(item), ensure_ascii=False, indent=2))
            return

        typer.echo(f"名称：{item.name}")
        typer.echo(f"路径：{item.path}")
        typer.echo(f"ID：{item.id}")
        typer.echo(f"类型：{item.kind}")
        typer.echo(f"大小：{format_bytes(item.size_bytes)} ({item.size_bytes} B)")
        if item.hash:
            typer.echo(f"哈希：{item.hash}")
        typer.echo(f"来源类型：{item.source_type}")
        if item.source_platform:
            typer.echo(f"来源平台：{item.source_platform}")
        if item.original_share_id:
            typer.echo(f"原分享 ID：{item.original_share_id}")
        if item.source_url:
            typer.echo(f"来源链接：{item.source_url}")
        if item.duration_sec is not None:
            typer.echo(f"时长：{item.duration_sec}s")
        if item.width and item.height:
            typer.echo(f"分辨率：{item.width}x{item.height}")
        if item.cloud_created_at:
            typer.echo(f"创建时间：{item.cloud_created_at.isoformat()}")
        if item.cloud_modified_at:
            typer.echo(f"修改时间：{item.cloud_modified_at.isoformat()}")
        typer.echo(f"状态：{'已移除' if item.trashed else '活跃'}")


@catalog_app.command("tree")
def catalog_tree(
    target: Annotated[str, typer.Argument(help="目录 ID 或 /路径，空表示根目录")] = "",
    depth: Annotated[
        int | None,
        typer.Option("--depth", min=0, help="最大展示深度，默认不限"),
    ] = None,
    min_size: Annotated[
        str | None,
        typer.Option("--min-size", help="最小文件大小，例如 500MB / 1GB"),
    ] = None,
    include_trashed: Annotated[
        bool,
        typer.Option("--trashed", help="包含已标记移除的记录"),
    ] = False,
    output: Annotated[
        Path | None,
        typer.Option("-o", "--output", help="导出到文件（.csv 或 .json）"),
    ] = None,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """从本地索引库导出嵌套树形结构（包含各文件 ID，零网络请求）。"""
    with common.command_errors():
        settings = common.get_settings()
        profile = common.get_active_profile() or "default"
        min_size_bytes = parse_size_bytes(min_size) if min_size else None

        async def _run() -> list[CatalogTreeNode]:
            async with common.catalog_repository(settings) as repo:
                return await CatalogService(repo).tree(
                    target,
                    profile=profile,
                    max_depth=depth,
                    include_trashed=include_trashed,
                )

        nodes = asyncio.run(_run())
        if min_size_bytes is not None:
            nodes = _filter_tree_min_size(nodes, min_size_bytes)

        if output is not None:
            output.parent.mkdir(parents=True, exist_ok=True)
            if output.suffix.lower() == ".csv":
                _export_tree_csv(nodes, output)
            else:
                payload = [node.model_dump(mode="json") for node in nodes]
                output.write_text(
                    json.dumps(payload, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            typer.secho(f"已导出目录树：{output}", fg=typer.colors.GREEN)
            return

        if json_output:
            typer.echo(
                json.dumps(
                    [node.model_dump(mode="json") for node in nodes],
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return
        typer.echo(target or "/")
        if not nodes:
            typer.echo("└── (空)")
            return
        _print_catalog_tree(nodes)


def _print_catalog_tree(nodes: list[CatalogTreeNode], prefix: str = "") -> None:
    for idx, node in enumerate(nodes):
        is_last = idx == len(nodes) - 1
        connector = "└── " if is_last else "├── "
        if node.kind == "folder":
            label = f"{node.name}/  [{node.id}]"
        else:
            label = f"{node.name}  ({format_bytes(node.size_bytes)})  [{node.id}]"
        typer.echo(f"{prefix}{connector}{label}")
        if node.children:
            child_prefix = f"{prefix}{'    ' if is_last else '│   '}"
            _print_catalog_tree(node.children, child_prefix)


def _filter_tree_min_size(
    nodes: list[CatalogTreeNode],
    min_size_bytes: int,
) -> list[CatalogTreeNode]:
    filtered: list[CatalogTreeNode] = []
    for node in nodes:
        if node.kind == "folder":
            children = _filter_tree_min_size(node.children, min_size_bytes)
            if children:
                filtered.append(node.model_copy(update={"children": children}))
        elif node.size_bytes >= min_size_bytes:
            filtered.append(node)
    return filtered


def _export_tree_csv(nodes: list[CatalogTreeNode], output: Path) -> None:
    with output.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["id", "parent_id", "path", "name", "kind", "size_bytes"])

        def _write(items: list[CatalogTreeNode]) -> None:
            for item in items:
                writer.writerow(
                    [item.id, item.parent_id, item.path, item.name, item.kind, item.size_bytes]
                )
                if item.children:
                    _write(item.children)

        _write(nodes)


def _serialize_file(item: CatalogRecord) -> dict[str, Any]:
    return {
        "profile": item.profile,
        "id": item.id,
        "parent_id": item.parent_id,
        "path": item.path,
        "name": item.name,
        "kind": item.kind,
        "size_bytes": item.size_bytes,
        "hash": item.hash,
        "source_type": item.source_type,
        "source_platform": item.source_platform,
        "source_url": item.source_url,
        "original_share_id": item.original_share_id,
        "duration_sec": item.duration_sec,
        "width": item.width,
        "height": item.height,
        "trashed": item.trashed,
        "cloud_created_at": item.cloud_created_at.isoformat() if item.cloud_created_at else None,
        "cloud_modified_at": (
            item.cloud_modified_at.isoformat() if item.cloud_modified_at else None
        ),
        "last_seen_at": item.last_seen_at.isoformat() if item.last_seen_at else None,
    }
