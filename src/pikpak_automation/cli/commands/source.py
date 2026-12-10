"""多平台创作者采集与订阅同步子命令."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Annotated, Any

import typer

from ...adapters.ytdlp import YtDlpClient
from ...core.config import validate_profile_name
from ...services.rename_service import OrganizeResult, ReconcileOutcome, RenameService
from ...services.source_service import SourceFetchResult, SourceService
from ...storage import CatalogRepository, Database, RenameRepository, SourceRepository
from ...tasks import JobKind
from .. import common
from .jobs import _print_submitted_job, _submit_job

source_app = typer.Typer(
    name="source",
    help="多平台创作者采集与订阅同步（基于 yt-dlp）。",
    no_args_is_help=True,
)


def _print_fetch_result(result: SourceFetchResult) -> None:
    typer.echo(
        f"站点：{result.source.site}  作者：{result.source.author or '-'}  "
        f"目标：{result.source.target_folder or '/'}  账号：{result.source.catalog_profile}"
    )
    if result.exported_file is not None:
        typer.echo(f"清单留档：{result.exported_file}")
    if result.dry_run:
        typer.echo(f"共解析 {len(result.entries)} 条（dry-run，未提交）：")
        for entry in result.entries:
            title = f"  {entry.title}" if entry.title else ""
            typer.echo(f"  {entry.webpage_url}{title}")
        return
    if not result.entries:
        typer.echo("未解析到任何视频链接")
        return

    for outcome in result.outcomes:
        mark = {"added": "+", "skipped": "=", "failed": "!"}[outcome.status]
        extra = outcome.error or (
            ", ".join(outcome.existing) if outcome.existing else (outcome.folder or "")
        )
        typer.echo(f"[{mark}] {outcome.url}  {extra}")

    added = sum(o.status == "added" for o in result.outcomes)
    skipped = sum(o.status == "skipped" for o in result.outcomes)
    failed = sum(o.status == "failed" for o in result.outcomes)
    tracked_info = f"，元数据快照 {result.tracked_videos}" if result.tracked_videos else ""
    renamed = sum(r.status == "done" for r in result.reconcile_outcomes)
    pending_rename = sum(r.status == "pending" for r in result.reconcile_outcomes)
    rename_info = ""
    if renamed or pending_rename:
        rename_info = f"，已重命名 {renamed}，待完成后重命名 {pending_rename}"
    typer.echo(
        f"完成：解析 {len(result.entries)}，新增 {added}，跳过 {skipped}，失败 {failed}{tracked_info}{rename_info}"
    )
    for rec in result.reconcile_outcomes:
        if rec.status == "done" and rec.new_name:
            typer.echo(f"  [R] {rec.old_name or rec.task_id} -> {rec.new_name}")
        elif rec.status == "conflict":
            typer.echo(f"  [!] 重命名冲突跳过 ({rec.video_id}): {rec.error or rec.new_name}")


@source_app.command("fetch")
def source_fetch(
    site_or_url: Annotated[str, typer.Argument(help="站点配置名（如 pornhub）或完整主页 URL")],
    author: Annotated[
        str | None,
        typer.Argument(help="博主标识（如 anastangel）；使用站点模板时必填"),
    ] = None,
    root: Annotated[str | None, typer.Option("--root", help="覆盖云端根目录，如 /Pornhub")] = None,
    author_opt: Annotated[
        str | None,
        typer.Option("--author", help="覆盖博主目录名（传完整 URL 时可用）"),
    ] = None,
    limit: Annotated[int | None, typer.Option("--limit", help="最多抓取最新 N 条")] = None,
    max_submit: Annotated[
        int | None,
        typer.Option("--max-submit", help="单次最多向 PikPak 提交 N 个新任务（默认 10）"),
    ] = None,
    delay: Annotated[
        float | None,
        typer.Option("--delay", help="向 PikPak 批量提交的间隔秒数"),
    ] = None,
    export: Annotated[
        bool | None,
        typer.Option("--export/--no-export", help="是否导出 URL 清单文件（默认按配置决定）"),
    ] = None,
    export_dir: Annotated[
        Path | None,
        typer.Option("--export-dir", help="临时指定 URL 清单导出目录"),
    ] = None,
    skip_existing: Annotated[
        bool,
        typer.Option("--skip-existing/--no-skip-existing", help="跳过本地索引中已有的来源链接"),
    ] = True,
    track: Annotated[
        bool | None,
        typer.Option("--track/--no-track", help="是否开启二阶段视频详情与热度快照入库"),
    ] = None,
    rename_by_id: Annotated[
        bool | None,
        typer.Option(
            "--rename-by-id/--no-rename-by-id", help="是否按 时间戳_唯一ID 重命名入库文件"
        ),
    ] = None,
    wait_rename: Annotated[
        float,
        typer.Option(
            "--wait-rename", help="提交后最多等待多少秒完成自动重命名（0 表示只检查即时完成）"
        ),
    ] = 0.0,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="只解析不提交 PikPak")] = False,
    as_job: Annotated[
        bool,
        typer.Option("--job", help="作为异步任务提交（由 pk server worker 执行）"),
    ] = False,
    max_attempts: Annotated[int, typer.Option("--max-attempts", help="--job 最大尝试次数")] = 3,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """抓取指定站点博主（或主页 URL）的视频列表并提交 PikPak 云下载."""
    with common.command_errors():
        effective_author = author_opt if author_opt is not None else author
        settings = common.get_settings()
        profile = common.get_active_profile()

        if as_job:
            if dry_run:
                raise ValueError("--dry-run 与 --job 不能同时使用")
            payload: dict[str, Any] = {
                "site_or_url": site_or_url,
                "author": effective_author,
                "root": root,
                "limit": limit,
                "max_submit": max_submit,
                "delay": delay,
                "skip_existing": skip_existing,
                "track_metadata": track,
                "export": export,
                "export_dir": str(export_dir) if export_dir is not None else None,
            }
            if profile is not None:
                payload["profile"] = profile
            info = asyncio.run(
                _submit_job(settings, JobKind.SOURCE_FETCH.value, payload, max_attempts)
            )
            _print_submitted_job(info, json_output)
            return

        service = SourceService(settings)

        async def _run() -> SourceFetchResult:
            should_track = track if track is not None else settings.ytdlp_track_metadata
            if dry_run:
                return await service.fetch_and_submit(
                    site_or_url,
                    effective_author,
                    root=root,
                    profile=profile,
                    limit=limit,
                    max_submit=max_submit,
                    delay=delay,
                    skip_existing=False,
                    dry_run=True,
                    export=export,
                    export_dir=export_dir,
                    track_metadata=track,
                    rename_by_id=rename_by_id,
                )
            database = Database(settings.database_url)
            await database.init()
            try:
                catalog_repo = (
                    CatalogRepository(database.session_factory) if skip_existing else None
                )
                source_repo = SourceRepository(database.session_factory) if should_track else None
                rename_repo = RenameRepository(database.session_factory)
                return await service.fetch_and_submit(
                    site_or_url,
                    effective_author,
                    root=root,
                    profile=profile,
                    limit=limit,
                    max_submit=max_submit,
                    delay=delay,
                    skip_existing=skip_existing,
                    dry_run=False,
                    export=export,
                    export_dir=export_dir,
                    track_metadata=track,
                    rename_by_id=rename_by_id,
                    wait_rename=wait_rename,
                    source_repo=source_repo,
                    catalog_repo=catalog_repo,
                    rename_repo=rename_repo,
                )
            finally:
                await database.dispose()

        result = asyncio.run(_run())
        if json_output:
            typer.echo(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
        else:
            _print_fetch_result(result)
        if any(o.status == "failed" for o in result.outcomes):
            raise typer.Exit(code=1)


@source_app.command("add")
def source_add(
    site: Annotated[str, typer.Argument(help="站点配置名（如 pornhub）")],
    author: Annotated[str, typer.Argument(help="博主标识（如 anastangel）")],
    url: Annotated[str | None, typer.Option("--url", help="自定义博主主页 URL 覆盖模板")] = None,
    root: Annotated[str | None, typer.Option("--root", help="覆盖云端根目录")] = None,
    account_profile: Annotated[
        str | None,
        typer.Option("--profile", help="该订阅绑定的 PikPak profile"),
    ] = None,
    limit: Annotated[int | None, typer.Option("--limit", help="默认抓取最新 N 条")] = None,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """添加或更新创作者订阅."""
    with common.command_errors():
        settings = common.get_settings()
        matched = settings.get_site_config(site)
        if matched is None and url is None:
            raise ValueError(f"未知站点配置: {site!r}，请先在 ytdlp_sites 配置或提供 --url")

        site_key = matched[0] if matched is not None else site
        homepage_url = url or matched[1].build_url(author)  # type: ignore[index]
        effective_profile = (
            validate_profile_name(account_profile)
            if account_profile is not None
            else common.get_active_profile()
        )
        if limit is not None and limit < 1:
            raise ValueError(f"limit 必须大于等于 1，当前为 {limit}")

        async def _run():
            async with common.source_repository(settings) as repo:
                return await repo.upsert(
                    site=site_key,
                    creator_uid=author,
                    homepage_url=homepage_url,
                    root=root,
                    profile=effective_profile,
                    fetch_limit=limit,
                    enabled=True,
                )

        creator = asyncio.run(_run())
        if json_output:
            typer.echo(
                json.dumps(
                    {
                        "id": creator.id,
                        "site": creator.site,
                        "author": creator.creator_uid,
                        "homepage_url": creator.homepage_url,
                        "root": creator.root,
                        "profile": creator.profile,
                        "fetch_limit": creator.fetch_limit,
                        "enabled": creator.enabled,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return
        typer.secho(
            f"已保存订阅：{creator.site}/{creator.creator_uid} ({creator.homepage_url})",
            fg=typer.colors.GREEN,
        )


@source_app.command("ls")
def source_ls(
    site: Annotated[str | None, typer.Option("--site", help="按站点筛选")] = None,
    show_all: Annotated[bool, typer.Option("--all", help="包含已停用的订阅")] = False,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """列出已订阅的创作者."""
    with common.command_errors():
        settings = common.get_settings()
        site_filter = site
        if site is not None:
            matched = settings.get_site_config(site)
            if matched is not None:
                site_filter = matched[0]

        async def _run():
            async with common.source_repository(settings) as repo:
                return await repo.list_creators(site=site_filter, enabled_only=not show_all)

        creators = asyncio.run(_run())
        if json_output:
            typer.echo(
                json.dumps(
                    [
                        {
                            "id": c.id,
                            "site": c.site,
                            "author": c.creator_uid,
                            "homepage_url": c.homepage_url,
                            "root": c.root,
                            "profile": c.profile,
                            "fetch_limit": c.fetch_limit,
                            "enabled": c.enabled,
                            "last_synced_at": c.last_synced_at.isoformat()
                            if c.last_synced_at
                            else None,
                        }
                        for c in creators
                    ],
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return
        if not creators:
            typer.echo("暂无订阅")
            return
        for c in creators:
            status = "on" if c.enabled else "off"
            synced = c.last_synced_at.strftime("%Y-%m-%d %H:%M") if c.last_synced_at else "-"
            prof = c.profile or "-"
            typer.echo(
                f"[{status:<3}] {c.site:<12} {c.creator_uid:<20} profile={prof}  last={synced}"
            )


@source_app.command("rm")
def source_rm(
    site: Annotated[str, typer.Argument(help="站点名")],
    author: Annotated[str, typer.Argument(help="博主标识")],
) -> None:
    """删除创作者订阅."""
    with common.command_errors():
        settings = common.get_settings()
        matched = settings.get_site_config(site)
        site_key = matched[0] if matched is not None else site

        async def _run() -> bool:
            async with common.source_repository(settings) as repo:
                return await repo.delete(site_key, author)

        if not asyncio.run(_run()):
            raise ValueError(f"未找到订阅：{site_key}/{author}")
        typer.secho(f"已删除订阅：{site_key}/{author}", fg=typer.colors.GREEN)


@source_app.command("enable")
def source_enable(
    site: Annotated[str, typer.Argument(help="站点名")],
    author: Annotated[str, typer.Argument(help="博主标识")],
) -> None:
    """启用创作者订阅."""
    _set_enabled(site, author, enabled=True)


@source_app.command("disable")
def source_disable(
    site: Annotated[str, typer.Argument(help="站点名")],
    author: Annotated[str, typer.Argument(help="博主标识")],
) -> None:
    """停用创作者订阅."""
    _set_enabled(site, author, enabled=False)


def _set_enabled(site: str, author: str, *, enabled: bool) -> None:
    with common.command_errors():
        settings = common.get_settings()
        matched = settings.get_site_config(site)
        site_key = matched[0] if matched is not None else site

        async def _run() -> bool:
            async with common.source_repository(settings) as repo:
                return await repo.set_enabled(site_key, author, enabled)

        if not asyncio.run(_run()):
            raise ValueError(f"未找到订阅：{site_key}/{author}")
        action = "已启用" if enabled else "已停用"
        typer.secho(f"{action}订阅：{site_key}/{author}", fg=typer.colors.GREEN)


@source_app.command("sync")
def source_sync(
    site: Annotated[str | None, typer.Option("--site", help="只同步指定站点")] = None,
    limit: Annotated[int | None, typer.Option("--limit", help="覆盖每次最多抓取条数")] = None,
    max_submit: Annotated[
        int | None,
        typer.Option("--max-submit", help="单次最多向 PikPak 提交 N 个新任务（默认 10）"),
    ] = None,
    delay: Annotated[float | None, typer.Option("--delay", help="覆盖提交间隔秒数")] = None,
    export: Annotated[
        bool | None,
        typer.Option("--export/--no-export", help="是否导出 URL 清单文件"),
    ] = None,
    export_dir: Annotated[
        Path | None,
        typer.Option("--export-dir", help="临时指定 URL 清单导出目录"),
    ] = None,
    skip_existing: Annotated[
        bool,
        typer.Option("--skip-existing/--no-skip-existing", help="跳过本地索引中已有的来源链接"),
    ] = True,
    track: Annotated[
        bool | None,
        typer.Option("--track/--no-track", help="是否开启二阶段视频详情与热度快照入库"),
    ] = None,
    rename_by_id: Annotated[
        bool | None,
        typer.Option(
            "--rename-by-id/--no-rename-by-id", help="是否按 时间戳_唯一ID 重命名入库文件"
        ),
    ] = None,
    wait_rename: Annotated[
        float,
        typer.Option(
            "--wait-rename", help="提交后最多等待多少秒完成自动重命名（0 表示只检查即时完成）"
        ),
    ] = 0.0,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="只解析不提交 PikPak")] = False,
    as_job: Annotated[
        bool,
        typer.Option("--job", help="作为异步任务提交（由 pk server worker 执行）"),
    ] = False,
    max_attempts: Annotated[int, typer.Option("--max-attempts", help="--job 最大尝试次数")] = 3,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """批量同步所有已启用的创作者订阅."""
    with common.command_errors():
        settings = common.get_settings()
        profile = common.get_active_profile()

        if as_job:
            if dry_run:
                raise ValueError("--dry-run 与 --job 不能同时使用")
            payload: dict[str, Any] = {
                "site": site,
                "limit": limit,
                "max_submit": max_submit,
                "delay": delay,
                "skip_existing": skip_existing,
                "track_metadata": track,
                "export": export,
                "export_dir": str(export_dir) if export_dir is not None else None,
            }
            if profile is not None:
                payload["profile"] = profile
            info = asyncio.run(
                _submit_job(settings, JobKind.SOURCE_SYNC.value, payload, max_attempts)
            )
            _print_submitted_job(info, json_output)
            return

        service = SourceService(settings)

        async def _run() -> list[SourceFetchResult]:
            database = Database(settings.database_url)
            await database.init()
            try:
                source_repo = SourceRepository(database.session_factory)
                catalog_repo = (
                    CatalogRepository(database.session_factory)
                    if skip_existing and not dry_run
                    else None
                )
                rename_repo = RenameRepository(database.session_factory) if not dry_run else None
                return await service.sync_creators(
                    source_repo,
                    site=site,
                    profile=profile,
                    limit=limit,
                    max_submit=max_submit,
                    delay=delay,
                    skip_existing=skip_existing,
                    dry_run=dry_run,
                    export=export,
                    export_dir=export_dir,
                    track_metadata=track,
                    rename_by_id=rename_by_id,
                    wait_rename=wait_rename,
                    catalog_repo=catalog_repo,
                    rename_repo=rename_repo,
                )
            finally:
                await database.dispose()

        results = asyncio.run(_run())
        if json_output:
            typer.echo(json.dumps([r.to_dict() for r in results], ensure_ascii=False, indent=2))
            return
        if not results:
            typer.echo("没有可同步的已启用订阅")
            return
        for res in results:
            _print_fetch_result(res)
            typer.echo("-" * 40)
        if any(o.status == "failed" for res in results for o in res.outcomes):
            raise typer.Exit(code=1)


@source_app.command("update")
def source_update() -> None:
    """执行 yt-dlp -U 更新本地采集器."""
    with common.command_errors():
        output = asyncio.run(SourceService(common.get_settings()).update_ytdlp())
        typer.secho(output or "yt-dlp 已更新", fg=typer.colors.GREEN)


@source_app.command("stats")
def source_stats(
    platform: Annotated[str | None, typer.Option("--platform", help="按平台筛选")] = None,
    author: Annotated[str | None, typer.Option("--author", help="按博主标识筛选")] = None,
    limit: Annotated[int, typer.Option("-l", "--limit", help="显示条数")] = 20,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """查看已追踪视频的最新热度指标与播放增量."""
    with common.command_errors():
        settings = common.get_settings()

        async def _run():
            async with common.source_repository(settings) as repo:
                return await repo.list_video_stats(
                    platform=platform,
                    author=author,
                    limit=limit,
                )

        rows = asyncio.run(_run())
        if json_output:
            typer.echo(
                json.dumps(
                    [
                        {
                            "platform": r.platform,
                            "video_id": r.video_id,
                            "author": r.author,
                            "title": r.title,
                            "webpage_url": r.webpage_url,
                            "upload_date": r.upload_date,
                            "duration": r.duration,
                            "view_count": r.view_count,
                            "like_count": r.like_count,
                            "comment_count": r.comment_count,
                            "like_rate_pct": r.like_rate_pct,
                            "view_delta": r.view_delta,
                            "scraped_at": r.scraped_at.isoformat(),
                        }
                        for r in rows
                    ],
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return
        if not rows:
            typer.echo("暂无已追踪的视频元数据（可在抓取时加 --track）")
            return
        for r in rows:
            delta_str = f" (+{r.view_delta})" if r.view_delta is not None else ""
            author_str = r.author or "-"
            typer.echo(
                f"[{r.platform}] {author_str:<16} views={r.view_count}{delta_str}  "
                f"likes={r.like_count} ({r.like_rate_pct:.2f}%)  {r.title[:50]}"
            )


@source_app.command("organize")
def source_organize(
    folder_path: Annotated[str, typer.Argument(help="要整理的云盘目录路径，如 /Pornhub/comatozze")],
    site: Annotated[
        str | None, typer.Option("--site", help="站点配置名（用于标题反查列表）")
    ] = None,
    author: Annotated[
        str | None, typer.Option("--author", help="博主标识（与 --site 配合）")
    ] = None,
    url: Annotated[
        str | None, typer.Option("--url", help="直接指定博主主页 URL（用于标题反查）")
    ] = None,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="只预览重命名与冲突清单，不实际修改")
    ] = False,
    no_details: Annotated[
        bool,
        typer.Option("--no-details", help="不调用 yt-dlp 抓取单视频详情（仅用本地库与列表信息）"),
    ] = False,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """按 时间戳_唯一ID 规范整理存量云盘目录, 并检测同 ID 重复文件."""
    with common.command_errors():
        settings = common.get_settings()
        profile = common.get_active_profile()
        catalog_profile = profile or "default"

        creator_url = url
        ytdlp_args: tuple[str, ...] = ()
        if site is not None:
            matched = settings.get_site_config(site)
            if matched is None and creator_url is None:
                raise ValueError(f"未知站点配置: {site!r}")
            if matched is not None:
                _, site_cfg = matched
                ytdlp_args = tuple(site_cfg.ytdlp_args)
                if creator_url is None and author:
                    creator_url = site_cfg.build_url(author)

        client = common.build_client(settings)
        ytdlp_client = YtDlpClient(executable=settings.ytdlp_path, timeout=settings.ytdlp_timeout)

        async def _run() -> OrganizeResult:
            database = Database(settings.database_url)
            await database.init()
            try:
                svc = RenameService(
                    client,
                    rename_repo=RenameRepository(database.session_factory),
                    catalog_repo=CatalogRepository(database.session_factory),
                    source_repo=SourceRepository(database.session_factory),
                    ytdlp_client=ytdlp_client,
                    profile=catalog_profile,
                )
                return await svc.organize_folder(
                    folder_path,
                    creator_url=creator_url,
                    ytdlp_args=ytdlp_args,
                    dry_run=dry_run,
                    fetch_missing_details=not no_details,
                )
            finally:
                await database.dispose()

        result = asyncio.run(_run())
        if json_output:
            typer.echo(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
            return

        mode_tag = " [dry-run]" if dry_run else ""
        typer.echo(f"目录：{result.folder}{mode_tag}  共 {result.total_files} 个文件")
        for item in result.items:
            if item.status in {"renamed", "planned"}:
                prefix = "->" if item.status == "renamed" else "~>"
                typer.echo(f"  [{prefix}] {item.old_name}  ==>  {item.new_name}")
            elif item.status == "conflict":
                typer.echo(f"  [!] 冲突跳过 ({item.video_id}): {item.old_name}  ({item.reason})")
            elif item.status == "unmatched":
                typer.echo(f"  [?] 未匹配: {item.old_name}")
            elif item.status == "failed":
                typer.echo(f"  [x] 失败: {item.old_name} ({item.reason})")

        if result.conflicts:
            typer.echo("\n检测到以下重复 video_id 冲突（未自动删除）：")
            for vid, names in result.conflicts.items():
                typer.echo(f"  - {vid}: {', '.join(names)}")

        summary = result.to_dict()["summary"]
        typer.echo(
            f"\n汇总：重命名 {summary['renamed']}，计划 {summary['planned']}，"
            f"已规范跳过 {summary['skipped_standard']}，冲突 {summary['conflict']}，"
            f"未匹配 {summary['unmatched']}，失败 {summary['failed']}"
        )


@source_app.command("reconcile")
def source_reconcile(
    limit: Annotated[int, typer.Option("-l", "--limit", help="最多处理条数")] = 100,
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """补漏处理已完成离线下载但尚未重命名的待重命名任务."""
    with common.command_errors():
        settings = common.get_settings()
        profile = common.get_active_profile()
        catalog_profile = profile or "default"
        client = common.build_client(settings)

        async def _run() -> list[ReconcileOutcome]:
            database = Database(settings.database_url)
            await database.init()
            try:
                svc = RenameService(
                    client,
                    rename_repo=RenameRepository(database.session_factory),
                    catalog_repo=CatalogRepository(database.session_factory),
                    profile=catalog_profile,
                )
                return await svc.reconcile_pending(limit=limit)
            finally:
                await database.dispose()

        outcomes = asyncio.run(_run())
        if json_output:
            typer.echo(json.dumps([o.to_dict() for o in outcomes], ensure_ascii=False, indent=2))
            return
        if not outcomes:
            typer.echo("暂无待重命名任务")
            return
        for o in outcomes:
            if o.status == "done":
                typer.echo(f"[+] {o.task_id}: {o.old_name} -> {o.new_name}")
            elif o.status == "pending":
                typer.echo(f"[.] {o.task_id}: 下载尚未完成")
            else:
                typer.echo(f"[!] {o.task_id} ({o.status}): {o.error or o.new_name}")
