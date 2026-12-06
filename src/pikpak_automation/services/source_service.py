"""创作者视频列表采集与 PikPak 云下载串联服务."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from ..adapters.pikpak.client import PikPakClient
from ..adapters.pikpak.executor import CommandExecutor
from ..adapters.ytdlp import YtDlpClient, YtDlpEntry, format_video_stem
from ..core.config import Settings, validate_profile_name
from ..storage.catalog_repository import CatalogRepository, normalize_source_url
from ..storage.models import Creator
from ..storage.rename_repository import RenameRepository
from ..storage.source_repository import SourceRepository, needs_detail_refresh
from .library_service import AddOutcome, LibraryService, join_target
from .rename_service import ReconcileOutcome, RenameService

logger = logging.getLogger(__name__)


def _sanitize_segment(value: str, *, fallback: str = "unknown") -> str:
    """将站点/作者名称清理为安全的单级目录或文件名前缀."""
    cleaned = value.strip().replace("/", "_").replace("\\", "_").replace(":", "_")
    return cleaned or fallback


def _default_client_factory(settings: Settings) -> Callable[[str | None], PikPakClient]:
    def _build(profile: str | None) -> PikPakClient:
        profile_dir = settings.resolve_profile_dir(profile)
        env: dict[str, str] | None = None
        if profile_dir is not None:
            profile_dir.mkdir(parents=True, exist_ok=True)
            env = {"PIKPAK_DIR": str(profile_dir)}
        executor = CommandExecutor(executable=settings.pikpak_cli_path, env=env)
        return PikPakClient(executor, timeout=settings.pikpak_timeout)

    return _build


@dataclass(frozen=True, slots=True)
class ResolvedSource:
    """解析后的采集目标与执行参数."""

    site: str
    author: str
    url: str
    root: str | None
    target_folder: str | None
    profile: str | None
    limit: int | None
    max_submit: int | None
    submit_delay: float
    ytdlp_args: tuple[str, ...] = ()
    rename_by_id: bool = True

    @property
    def catalog_profile(self) -> str:
        """用于 CatalogRepository 索引隔离的 profile 名称."""
        return self.profile or "default"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class SourceFetchResult:
    """单次创作者采集与入库结果."""

    source: ResolvedSource
    entries: list[YtDlpEntry] = field(default_factory=list)
    outcomes: list[AddOutcome] = field(default_factory=list)
    exported_file: Path | None = None
    dry_run: bool = False
    tracked_videos: int = 0
    reconcile_outcomes: list[ReconcileOutcome] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source.to_dict(),
            "entries": [asdict(entry) for entry in self.entries],
            "outcomes": [outcome.to_dict() for outcome in self.outcomes],
            "reconcile_outcomes": [r.to_dict() for r in self.reconcile_outcomes],
            "exported_file": str(self.exported_file) if self.exported_file else None,
            "dry_run": self.dry_run,
            "tracked_videos": self.tracked_videos,
            "summary": {
                "fetched": len(self.entries),
                "tracked": self.tracked_videos,
                "added": sum(o.status == "added" for o in self.outcomes),
                "skipped": sum(o.status == "skipped" for o in self.outcomes),
                "failed": sum(o.status == "failed" for o in self.outcomes),
                "renamed": sum(r.status == "done" for r in self.reconcile_outcomes),
            },
        }


class SourceService:
    """将 yt-dlp.exe 采集、本地可选留档、索引去重与 PikPak 云下载串成闭环."""

    def __init__(
        self,
        settings: Settings,
        ytdlp_client: YtDlpClient | None = None,
        *,
        client_factory: Callable[[str | None], PikPakClient] | None = None,
    ) -> None:
        self._settings = settings
        self._ytdlp = ytdlp_client or YtDlpClient(
            executable=settings.ytdlp_path,
            timeout=settings.ytdlp_timeout,
        )
        self._client_factory = client_factory or _default_client_factory(settings)

    def resolve_profile(
        self,
        explicit_profile: str | None = None,
        *,
        creator_profile: str | None = None,
        site_profile: str | None = None,
    ) -> str | None:
        """按优先级解析生效 profile: 显式参数 > 订阅记录 > 站点配置 > default_profile."""
        for candidate in (
            explicit_profile,
            creator_profile,
            site_profile,
            self._settings.default_profile,
        ):
            if candidate is not None and candidate.strip():
                return validate_profile_name(candidate.strip())
        return None

    def resolve_target(
        self,
        site_or_url: str,
        author: str | None = None,
        *,
        root: str | None = None,
        profile: str | None = None,
        limit: int | None = None,
        max_submit: int | None = None,
        delay: float | None = None,
        rename_by_id: bool | None = None,
        creator: Creator | None = None,
    ) -> ResolvedSource:
        """解析站点模板或直接 URL, 返回完整采集上下文."""
        target = site_or_url.strip()
        if not target:
            raise ValueError("站点名或目标 URL 不能为空")
        if delay is not None and delay < 0:
            raise ValueError(f"delay 不能为负数，当前为 {delay}")
        if limit is not None and limit < 1:
            raise ValueError(f"limit 必须大于等于 1，当前为 {limit}")
        if max_submit is not None and max_submit < 1:
            raise ValueError(f"max_submit 必须大于等于 1，当前为 {max_submit}")

        if target.lower().startswith(("http://", "https://")):
            effective_author = (author or (creator.creator_uid if creator else "")).strip()
            effective_root = root if root is not None else (creator.root if creator else None)
            effective_profile = self.resolve_profile(
                profile,
                creator_profile=creator.profile if creator else None,
            )
            effective_limit = (
                limit if limit is not None else (creator.fetch_limit if creator else None)
            )
            effective_max_submit = (
                max_submit if max_submit is not None else self._settings.ytdlp_max_submit
            )
            effective_delay = delay if delay is not None else 0.0
            site_name = creator.site if creator else "custom"
            effective_rename = (
                rename_by_id
                if rename_by_id is not None
                else self._settings.ytdlp_rename_by_id
            )
            return ResolvedSource(
                site=site_name,
                author=effective_author,
                url=target,
                root=effective_root,
                target_folder=join_target(effective_root, effective_author or None),
                profile=effective_profile,
                limit=effective_limit,
                max_submit=effective_max_submit,
                submit_delay=effective_delay,
                ytdlp_args=(),
                rename_by_id=effective_rename,
            )

        matched = self._settings.get_site_config(target)
        if matched is None:
            raise ValueError(
                f"未知站点配置: {target!r}，请先在 ytdlp_sites 中配置或直接传入完整 URL"
            )
        site_key, site_cfg = matched
        effective_author = (author or (creator.creator_uid if creator else "")).strip()
        if not effective_author:
            raise ValueError(f"站点 {site_key} 需要指定作者标识 author")

        url = (
            creator.homepage_url
            if creator is not None and creator.homepage_url
            else site_cfg.build_url(effective_author)
        )
        effective_root = (
            root
            if root is not None
            else (
                creator.root if creator is not None and creator.root is not None else site_cfg.root
            )
        )
        effective_profile = self.resolve_profile(
            profile,
            creator_profile=creator.profile if creator else None,
            site_profile=site_cfg.profile,
        )
        effective_limit = (
            limit
            if limit is not None
            else (
                creator.fetch_limit
                if creator is not None and creator.fetch_limit is not None
                else site_cfg.default_limit
            )
        )
        effective_max_submit = (
            max_submit
            if max_submit is not None
            else (
                site_cfg.max_submit
                if site_cfg.max_submit is not None
                else self._settings.ytdlp_max_submit
            )
        )
        effective_delay = delay if delay is not None else site_cfg.submit_delay
        effective_rename = (
            rename_by_id
            if rename_by_id is not None
            else (
                site_cfg.rename_by_id
                if site_cfg.rename_by_id is not None
                else self._settings.ytdlp_rename_by_id
            )
        )
        return ResolvedSource(
            site=site_key,
            author=effective_author,
            url=url,
            root=effective_root,
            target_folder=join_target(effective_root, effective_author),
            profile=effective_profile,
            limit=effective_limit,
            max_submit=effective_max_submit,
            submit_delay=effective_delay,
            ytdlp_args=tuple(site_cfg.ytdlp_args),
            rename_by_id=effective_rename,
        )

    def export_entries(
        self,
        source: ResolvedSource,
        entries: list[YtDlpEntry],
        export_dir: Path | None = None,
        *,
        today: date | None = None,
    ) -> Path:
        """将采集到的 URL 清单按 <Site>/<Author>/<Author>_urls_YYYY-MM-DD.txt 落盘."""
        base_dir = export_dir or self._settings.ytdlp_export_dir
        if base_dir is None:
            raise ValueError("未配置导出目录 ytdlp_export_dir")

        site_seg = _sanitize_segment(source.site, fallback="custom")
        author_seg = _sanitize_segment(source.author, fallback="playlist")
        day_str = (today or date.today()).isoformat()
        target_dir = base_dir / site_seg / author_seg
        target_dir.mkdir(parents=True, exist_ok=True)
        out_path = target_dir / f"{author_seg}_urls_{day_str}.txt"
        content = "\n".join(entry.webpage_url for entry in entries)
        if content:
            content += "\n"
        out_path.write_text(content, encoding="utf-8")
        return out_path

    async def fetch_and_submit(
        self,
        site_or_url: str,
        author: str | None = None,
        *,
        root: str | None = None,
        profile: str | None = None,
        limit: int | None = None,
        max_submit: int | None = None,
        delay: float | None = None,
        skip_existing: bool = True,
        dry_run: bool = False,
        export: bool | None = None,
        export_dir: Path | None = None,
        track_metadata: bool | None = None,
        rename_by_id: bool | None = None,
        wait_rename: float = 0.0,
        creator: Creator | None = None,
        source_repo: SourceRepository | None = None,
        catalog_repo: CatalogRepository | None = None,
        rename_repo: RenameRepository | None = None,
        on_progress: Callable[[int, int], Awaitable[None]] | None = None,
        cancel_check: Callable[[], Awaitable[bool]] | None = None,
    ) -> SourceFetchResult:
        """执行 yt-dlp 抓取, 可选落盘、二阶段元数据追踪并提交 PikPak 云下载."""
        source = self.resolve_target(
            site_or_url,
            author,
            root=root,
            profile=profile,
            limit=limit,
            max_submit=max_submit,
            delay=delay,
            rename_by_id=rename_by_id,
            creator=creator,
        )
        entries = await self._ytdlp.afetch_playlist(
            source.url,
            limit=source.limit,
            extra_args=source.ytdlp_args,
        )

        exported_file: Path | None = None
        should_export = (
            export
            if export is not None
            else (self._settings.ytdlp_export_dir is not None or export_dir is not None)
        )
        if should_export and entries:
            exported_file = self.export_entries(source, entries, export_dir=export_dir)

        should_track = (
            track_metadata if track_metadata is not None else self._settings.ytdlp_track_metadata
        )
        tracked_videos = 0
        if should_track and not dry_run and entries and source_repo is not None:
            tracked_videos = await self._track_entries_metadata(
                source_repo,
                entries,
                extra_args=source.ytdlp_args,
                creator_id=creator.id if creator is not None else None,
                cancel_check=cancel_check,
            )

        if dry_run or not entries:
            return SourceFetchResult(
                source=source,
                entries=entries,
                outcomes=[],
                exported_file=exported_file,
                dry_run=dry_run,
                tracked_videos=tracked_videos,
            )

        if skip_existing and catalog_repo is None:
            raise ValueError("启用 skip_existing 时必须提供 catalog_repo")

        client = self._client_factory(source.profile)
        library = LibraryService(client, catalog_repo, profile=source.catalog_profile)
        items = [(entry.webpage_url, source.target_folder) for entry in entries]
        video_ids = {
            normalize_source_url(entry.webpage_url): entry.video_id
            for entry in entries
            if entry.video_id
        }

        async def _progress(index: int, total: int) -> None:
            if source.submit_delay > 0 and index > 0:
                await asyncio.sleep(source.submit_delay)
            if on_progress is not None:
                await on_progress(index, total)

        outcomes = await library.add_many(
            items,
            skip_existing=skip_existing,
            max_added=source.max_submit,
            video_ids=video_ids,
            on_progress=_progress,
            cancel_check=cancel_check,
        )

        reconcile_outcomes: list[ReconcileOutcome] = []
        if source.rename_by_id and rename_repo is not None:
            reconcile_outcomes = await self._enqueue_and_reconcile(
                client=client,
                source=source,
                entries=entries,
                outcomes=outcomes,
                source_repo=source_repo,
                catalog_repo=catalog_repo,
                rename_repo=rename_repo,
                wait_rename=wait_rename,
                cancel_check=cancel_check,
            )

        return SourceFetchResult(
            source=source,
            entries=entries,
            outcomes=outcomes,
            reconcile_outcomes=reconcile_outcomes,
            exported_file=exported_file,
            dry_run=False,
            tracked_videos=tracked_videos,
        )

    async def _enqueue_and_reconcile(
        self,
        *,
        client: PikPakClient,
        source: ResolvedSource,
        entries: list[YtDlpEntry],
        outcomes: list[AddOutcome],
        source_repo: SourceRepository | None,
        catalog_repo: CatalogRepository | None,
        rename_repo: RenameRepository,
        wait_rename: float,
        cancel_check: Callable[[], Awaitable[bool]] | None,
    ) -> list[ReconcileOutcome]:
        entry_by_url = {normalize_source_url(e.webpage_url): e for e in entries}
        added_pairs = [
            (o, entry_by_url.get(normalize_source_url(o.url)))
            for o in outcomes
            if o.status == "added" and o.task_id
        ]
        if not added_pairs:
            return []

        known_map = {}
        if source_repo is not None:
            keys = [(e.platform, e.video_id) for _, e in added_pairs if e is not None and e.video_id]
            known_map = await source_repo.get_videos_map(keys)

        added_task_ids: set[str] = set()
        for outcome, entry in added_pairs:
            if entry is None or not entry.video_id or not outcome.task_id:
                continue
            upload_ts: int | None = None
            upload_date: str | None = None
            known = known_map.get((entry.platform, entry.video_id))
            if known is not None:
                upload_date = known.upload_date
                raw_ts = (known.extra_data or {}).get("upload_timestamp")
                if isinstance(raw_ts, int) and raw_ts > 0:
                    upload_ts = raw_ts
            if upload_ts is None and upload_date is None:
                try:
                    detail = await self._ytdlp.afetch_video_detail(
                        entry.webpage_url,
                        extra_args=source.ytdlp_args,
                    )
                    if detail is not None:
                        upload_ts = detail.upload_timestamp
                        upload_date = detail.upload_date
                        if source_repo is not None:
                            await source_repo.record_video_snapshot(detail)
                except Exception as exc:
                    logger.debug("获取视频时间信息失败 (%s): %s", entry.webpage_url, exc)

            stem = format_video_stem(
                video_id=entry.video_id,
                upload_timestamp=upload_ts,
                upload_date=upload_date,
            )
            await rename_repo.enqueue(
                task_id=outcome.task_id,
                profile=source.catalog_profile,
                platform=entry.platform,
                video_id=entry.video_id,
                target_stem=stem,
                folder_id=outcome.folder_id,
                source_url=entry.webpage_url,
            )
            added_task_ids.add(outcome.task_id)

        if not added_task_ids:
            return []
        rename_svc = RenameService(
            client,
            rename_repo=rename_repo,
            catalog_repo=catalog_repo,
            profile=source.catalog_profile,
        )
        if wait_rename > 0:
            return await rename_svc.wait_and_reconcile(
                added_task_ids,
                timeout=wait_rename,
                cancel_check=cancel_check,
            )
        return await rename_svc.reconcile_pending(task_ids=added_task_ids)

    async def _track_entries_metadata(
        self,
        source_repo: SourceRepository,
        entries: list[YtDlpEntry],
        *,
        extra_args: tuple[str, ...],
        creator_id: int | None,
        cancel_check: Callable[[], Awaitable[bool]] | None,
    ) -> int:
        """二阶段采集: 仅对新视频或到达刷新衰减周期的老视频抓取详情并写入快照."""
        keys = [(e.platform, e.video_id) for e in entries if e.video_id]
        existing = await source_repo.get_videos_map(keys)
        now = datetime.now(UTC)
        tracked = 0

        for entry in entries:
            if cancel_check is not None and await cancel_check():
                break
            if entry.video_id:
                known = existing.get((entry.platform, entry.video_id))
                if known is not None and not needs_detail_refresh(known, now=now):
                    continue
            try:
                detail = await self._ytdlp.afetch_video_detail(
                    entry.webpage_url,
                    extra_args=extra_args,
                )
            except Exception as exc:
                logger.warning("抓取视频详情失败 (%s): %s", entry.webpage_url, exc)
                continue
            if detail is None:
                continue
            await source_repo.record_video_snapshot(
                detail,
                creator_id=creator_id,
                scraped_at=now,
            )
            tracked += 1
        return tracked

    async def update_ytdlp(self) -> str:
        """执行 yt-dlp -U 自我热更新."""
        return await self._ytdlp.aupdate_self()

    async def sync_creators(
        self,
        source_repo: SourceRepository,
        *,
        site: str | None = None,
        profile: str | None = None,
        limit: int | None = None,
        max_submit: int | None = None,
        delay: float | None = None,
        skip_existing: bool = True,
        dry_run: bool = False,
        export: bool | None = None,
        export_dir: Path | None = None,
        track_metadata: bool | None = None,
        rename_by_id: bool | None = None,
        wait_rename: float = 0.0,
        catalog_repo: CatalogRepository | None = None,
        rename_repo: RenameRepository | None = None,
        on_creator_done: Callable[[int, int, SourceFetchResult], Awaitable[None]] | None = None,
        cancel_check: Callable[[], Awaitable[bool]] | None = None,
    ) -> list[SourceFetchResult]:
        """批量同步所有已启用的创作者订阅."""
        if not dry_run and self._settings.ytdlp_auto_update:
            try:
                await self.update_ytdlp()
            except Exception as exc:
                logger.warning("前置 yt-dlp -U 更新失败，继续同步: %s", exc)
        site_filter = site
        if site is not None:
            matched = self._settings.get_site_config(site)
            if matched is not None:
                site_filter = matched[0]
        creators = await source_repo.list_creators(site=site_filter, enabled_only=True)
        results: list[SourceFetchResult] = []
        total = len(creators)

        for idx, creator in enumerate(creators, start=1):
            if cancel_check is not None and await cancel_check():
                break
            res = await self.fetch_and_submit(
                creator.site,
                creator.creator_uid,
                profile=profile,
                limit=limit,
                max_submit=max_submit,
                delay=delay,
                skip_existing=skip_existing,
                dry_run=dry_run,
                export=export,
                export_dir=export_dir,
                track_metadata=track_metadata,
                rename_by_id=rename_by_id,
                wait_rename=wait_rename,
                creator=creator,
                source_repo=source_repo,
                catalog_repo=catalog_repo,
                rename_repo=rename_repo,
                cancel_check=cancel_check,
            )
            if not dry_run:
                await source_repo.mark_synced(creator.id, datetime.now(UTC))
            results.append(res)
            if on_creator_done is not None:
                await on_creator_done(idx, total, res)

        return results
