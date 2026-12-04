"""创作者订阅仓储单元测试."""

from __future__ import annotations

import unittest
from datetime import UTC, datetime, timedelta

from pikpak_automation.adapters.ytdlp import YtDlpVideoDetail
from pikpak_automation.storage import Database, SourceRepository
from pikpak_automation.storage.source_repository import needs_detail_refresh


class SourceRepositoryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db = Database("sqlite+aiosqlite:///:memory:")
        await self.db.init()
        self.repo = SourceRepository(self.db.session_factory)

    async def asyncTearDown(self) -> None:
        await self.db.dispose()

    async def test_upsert_get_and_update(self) -> None:
        created = await self.repo.upsert(
            site="Pornhub",
            creator_uid="anastangel",
            homepage_url="https://www.pornhub.com/model/anastangel/videos",
            root="/Pornhub",
            profile="myuyu",
            fetch_limit=20,
        )
        self.assertIsNotNone(created.id)
        self.assertEqual(created.site, "Pornhub")
        self.assertEqual(created.creator_uid, "anastangel")
        self.assertTrue(created.enabled)

        updated = await self.repo.upsert(
            site="Pornhub",
            creator_uid="anastangel",
            homepage_url="https://www.pornhub.com/model/anastangel/videos",
            root="/Pornhub",
            profile=None,
            fetch_limit=50,
            enabled=False,
        )
        self.assertEqual(updated.id, created.id)
        self.assertEqual(updated.fetch_limit, 50)
        self.assertIsNone(updated.profile)
        self.assertFalse(updated.enabled)

        fetched = await self.repo.get_by_site_uid("Pornhub", "anastangel")
        self.assertIsNotNone(fetched)
        assert fetched is not None
        self.assertEqual(fetched.id, created.id)

    async def test_list_enable_mark_synced_and_delete(self) -> None:
        c1 = await self.repo.upsert(
            site="Pornhub",
            creator_uid="b_user",
            homepage_url="https://www.pornhub.com/model/b_user/videos",
        )
        c2 = await self.repo.upsert(
            site="xvideos",
            creator_uid="a_user",
            homepage_url="https://www.xvideos.com/models/a_user",
            enabled=False,
        )

        all_rows = await self.repo.list_creators()
        self.assertEqual([r.id for r in all_rows], [c1.id, c2.id])

        enabled_rows = await self.repo.list_creators(enabled_only=True)
        self.assertEqual([r.id for r in enabled_rows], [c1.id])

        self.assertTrue(await self.repo.set_enabled("xvideos", "a_user", True))
        x_rows = await self.repo.list_creators(site="xvideos", enabled_only=True)
        self.assertEqual(len(x_rows), 1)

        sync_ts = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
        await self.repo.mark_synced(c1.id, sync_ts)
        refreshed = await self.repo.get(c1.id)
        self.assertIsNotNone(refreshed)
        assert refreshed is not None
        self.assertIsNotNone(refreshed.last_synced_at)

        self.assertTrue(await self.repo.delete("xvideos", "a_user"))
        self.assertFalse(await self.repo.delete("xvideos", "a_user"))

    async def test_video_snapshots_decay_and_stats(self) -> None:
        creator = await self.repo.upsert(
            site="Pornhub",
            creator_uid="anastangel",
            homepage_url="https://www.pornhub.com/model/anastangel/videos",
        )
        t1 = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
        t2 = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)

        await self.repo.record_video_snapshot(
            YtDlpVideoDetail(
                platform="pornhub",
                video_id="ph1",
                title="Video 1",
                webpage_url="https://pornhub.com/v1",
                upload_date="20261130",
                duration=120,
                view_count=1000,
                like_count=50,
                comment_count=3,
                tags=["tag1"],
            ),
            creator_id=creator.id,
            scraped_at=t1,
        )
        await self.repo.record_video_snapshot(
            YtDlpVideoDetail(
                platform="pornhub",
                video_id="ph1",
                title="Video 1",
                webpage_url="https://pornhub.com/v1",
                upload_date="20261130",
                duration=120,
                view_count=1500,
                like_count=75,
                comment_count=4,
            ),
            creator_id=creator.id,
            scraped_at=t2,
        )

        videos = await self.repo.get_videos_map([("pornhub", "ph1")])
        self.assertIn(("pornhub", "ph1"), videos)
        v = videos[("pornhub", "ph1")]
        self.assertFalse(needs_detail_refresh(v, now=t2 + timedelta(hours=12)))
        self.assertTrue(needs_detail_refresh(v, now=t2 + timedelta(hours=25)))

        stats = await self.repo.list_video_stats(platform="pornhub", author="anastangel")
        self.assertEqual(len(stats), 1)
        self.assertEqual(stats[0].view_count, 1500)
        self.assertEqual(stats[0].view_delta, 500)
        self.assertEqual(stats[0].like_rate_pct, 5.0)


if __name__ == "__main__":
    unittest.main()
