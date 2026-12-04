"""SourceService 单元测试."""

from __future__ import annotations

import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from pikpak_automation.adapters.ytdlp import YtDlpEntry, YtDlpVideoDetail
from pikpak_automation.core.config import Settings, SiteConfig
from pikpak_automation.services.source_service import SourceService
from pikpak_automation.storage import CatalogRepository, Database, SourceRepository


class SourceServiceTests(unittest.IsolatedAsyncioTestCase):
    def _make_settings(self, export_dir: Path | None = None) -> Settings:
        return Settings(
            default_profile="default_cfg",
            ytdlp_export_dir=export_dir,
            ytdlp_sites={
                "Pornhub": SiteConfig(
                    url_template="https://www.pornhub.com/model/{author}/videos",
                    root="/Pornhub",
                    ytdlp_args=["--sleep-requests", "2"],
                    profile="site_prof",
                    default_limit=15,
                    submit_delay=0.0,
                )
            },
        )

    async def test_resolve_target_site_and_profile_priority(self) -> None:
        service = SourceService(self._make_settings())

        resolved = service.resolve_target("pornhub", "anastangel")
        self.assertEqual(resolved.site, "Pornhub")
        self.assertEqual(resolved.url, "https://www.pornhub.com/model/anastangel/videos")
        self.assertEqual(resolved.target_folder, "/Pornhub/anastangel")
        self.assertEqual(resolved.profile, "site_prof")
        self.assertEqual(resolved.limit, 15)
        self.assertEqual(resolved.max_submit, 10)
        self.assertEqual(resolved.ytdlp_args, ("--sleep-requests", "2"))

        overridden = service.resolve_target(
            "pornhub",
            "anastangel",
            profile="myuyu",
            limit=5,
            root="/Custom",
        )
        self.assertEqual(overridden.profile, "myuyu")
        self.assertEqual(overridden.limit, 5)
        self.assertEqual(overridden.target_folder, "/Custom/anastangel")

        direct = service.resolve_target(
            "https://www.xvideos.com/models/demo",
            author="demo",
            root="/xvideos",
        )
        self.assertEqual(direct.site, "custom")
        self.assertEqual(direct.target_folder, "/xvideos/demo")
        self.assertEqual(direct.profile, "default_cfg")

    async def test_fetch_and_submit_with_export_and_dedup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            export_dir = Path(tmp) / "exports"
            settings = self._make_settings(export_dir=export_dir)
            ytdlp = MagicMock()
            ytdlp.afetch_playlist = AsyncMock(
                return_value=[
                    YtDlpEntry("pornhub", "v1", "Video 1", "https://pornhub.com/v1"),
                    YtDlpEntry("pornhub", "v2", "Video 2", "https://pornhub.com/v2"),
                ]
            )
            fake_client = MagicMock()
            seen_profiles: list[str | None] = []

            def _factory(profile: str | None):
                seen_profiles.append(profile)
                return fake_client

            db = Database("sqlite+aiosqlite:///:memory:")
            await db.init()
            try:
                catalog_repo = CatalogRepository(db.session_factory)
                service = SourceService(settings, ytdlp, client_factory=_factory)

                with patch(
                    "pikpak_automation.services.source_service.LibraryService"
                ) as mock_lib_cls:
                    mock_lib = mock_lib_cls.return_value
                    mock_lib.add_many = AsyncMock(return_value=[])
                    result = await service.fetch_and_submit(
                        "pornhub",
                        "anastangel",
                        catalog_repo=catalog_repo,
                    )

                self.assertEqual(seen_profiles, ["site_prof"])
                self.assertIsNotNone(result.exported_file)
                assert result.exported_file is not None
                self.assertTrue(result.exported_file.is_file())
                expected_name = f"anastangel_urls_{date.today().isoformat()}.txt"
                self.assertEqual(result.exported_file.name, expected_name)
                self.assertEqual(
                    result.exported_file.read_text(encoding="utf-8").splitlines(),
                    ["https://pornhub.com/v1", "https://pornhub.com/v2"],
                )
                mock_lib.add_many.assert_awaited_once()
                call_args = mock_lib.add_many.call_args
                self.assertEqual(call_args.kwargs["max_added"], 10)
                self.assertEqual(
                    call_args.args[0],
                    [
                        ("https://pornhub.com/v1", "/Pornhub/anastangel"),
                        ("https://pornhub.com/v2", "/Pornhub/anastangel"),
                    ],
                )
            finally:
                await db.dispose()

    async def test_fetch_and_submit_dry_run_skips_pikpak(self) -> None:
        settings = self._make_settings()
        ytdlp = MagicMock()
        ytdlp.afetch_playlist = AsyncMock(
            return_value=[YtDlpEntry("pornhub", "v1", "Video 1", "https://pornhub.com/v1")]
        )
        client_factory = MagicMock()
        service = SourceService(settings, ytdlp, client_factory=client_factory)

        res = await service.fetch_and_submit("pornhub", "anastangel", dry_run=True)
        self.assertTrue(res.dry_run)
        self.assertEqual(len(res.entries), 1)
        self.assertEqual(res.outcomes, [])
        client_factory.assert_not_called()

    async def test_sync_creators_updates_last_synced(self) -> None:
        settings = self._make_settings()
        ytdlp = MagicMock()
        ytdlp.afetch_playlist = AsyncMock(return_value=[])
        service = SourceService(settings, ytdlp, client_factory=MagicMock())

        db = Database("sqlite+aiosqlite:///:memory:")
        await db.init()
        try:
            source_repo = SourceRepository(db.session_factory)
            creator = await source_repo.upsert(
                site="Pornhub",
                creator_uid="anastangel",
                homepage_url="https://www.pornhub.com/model/anastangel/videos",
                root="/Pornhub",
            )
            results = await service.sync_creators(source_repo, skip_existing=False)
            self.assertEqual(len(results), 1)
            refreshed = await source_repo.get(creator.id)
            self.assertIsNotNone(refreshed)
            assert refreshed is not None
            self.assertIsNotNone(refreshed.last_synced_at)
        finally:
            await db.dispose()

    async def test_max_submit_caps_new_pikpak_tasks(self) -> None:
        settings = Settings(ytdlp_max_submit=2)
        ytdlp = MagicMock()
        ytdlp.afetch_playlist = AsyncMock(
            return_value=[
                YtDlpEntry("pornhub", f"v{i}", f"Video {i}", f"https://pornhub.com/v{i}")
                for i in range(5)
            ]
        )
        added_urls: list[str] = []

        def _fake_add(url: str, *, parent_id: str = "") -> dict[str, str]:
            added_urls.append(url)
            return {"task_id": f"t-{len(added_urls)}", "file_name": f"f-{len(added_urls)}"}

        fake_client = MagicMock()
        service = SourceService(settings, ytdlp, client_factory=lambda _p: fake_client)
        with (
            patch("pikpak_automation.services.library_service.FileService") as mock_fs,
            patch("pikpak_automation.services.library_service.CloudTaskService") as mock_cts,
        ):
            mock_fs.return_value.ensure_folder_path.return_value = "folder-1"
            mock_cts.return_value.add.side_effect = _fake_add
            res = await service.fetch_and_submit(
                "https://www.pornhub.com/model/anastangel/videos",
                author="anastangel",
                root="/Pornhub",
                skip_existing=False,
            )

        self.assertEqual(len(res.entries), 5)
        self.assertEqual(len(added_urls), 2)
        self.assertEqual(len(res.outcomes), 2)

    async def test_two_stage_metadata_tracking_skips_fresh_videos(self) -> None:
        settings = Settings(ytdlp_track_metadata=True)
        ytdlp = MagicMock()
        ytdlp.afetch_playlist = AsyncMock(
            return_value=[YtDlpEntry("pornhub", "ph1", "Video 1", "https://pornhub.com/v1")]
        )
        ytdlp.afetch_video_detail = AsyncMock(
            return_value=YtDlpVideoDetail(
                platform="pornhub",
                video_id="ph1",
                title="Video 1",
                webpage_url="https://pornhub.com/v1",
                upload_date="20990101",
                view_count=500,
                like_count=25,
            )
        )
        db = Database("sqlite+aiosqlite:///:memory:")
        await db.init()
        try:
            source_repo = SourceRepository(db.session_factory)
            service = SourceService(settings, ytdlp, client_factory=lambda _p: MagicMock())
            with (
                patch("pikpak_automation.services.library_service.FileService") as mock_fs,
                patch("pikpak_automation.services.library_service.CloudTaskService") as mock_cts,
            ):
                mock_fs.return_value.ensure_folder_path.return_value = "folder-1"
                mock_cts.return_value.add.return_value = {"task_id": "t1", "file_name": "f1"}

                res1 = await service.fetch_and_submit(
                    "https://www.pornhub.com/model/anastangel/videos",
                    author="anastangel",
                    root="/Pornhub",
                    skip_existing=False,
                    source_repo=source_repo,
                )
                self.assertEqual(res1.tracked_videos, 1)

                res2 = await service.fetch_and_submit(
                    "https://www.pornhub.com/model/anastangel/videos",
                    author="anastangel",
                    root="/Pornhub",
                    skip_existing=False,
                    source_repo=source_repo,
                )
                self.assertEqual(res2.tracked_videos, 0)
                self.assertEqual(ytdlp.afetch_video_detail.await_count, 1)
        finally:
            await db.dispose()


if __name__ == "__main__":
    unittest.main()
