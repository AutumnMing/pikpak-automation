"""云端文件本地索引仓储单元测试."""

import unittest
from datetime import UTC, datetime, timedelta

from pikpak_automation.storage import CatalogEntry, CatalogRepository, Database


class CatalogRepositoryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.database = Database("sqlite+aiosqlite:///:memory:")
        await self.database.init()
        self.repo = CatalogRepository(self.database.session_factory)

    async def asyncTearDown(self):
        await self.database.dispose()

    async def test_upsert_idempotent_and_profile_isolation(self):
        now = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
        entry = CatalogEntry(
            id="f1",
            parent_id="d1",
            path="/Movies/a.mp4",
            name="a.mp4",
            kind="file",
            profile="default",
            size_bytes=1024,
            hash="h1",
            source_url="https://example.com/1",
            duration_sec=120,
            width=1920,
            height=1080,
            raw_data={"id": "f1", "params": {"url": "https://example.com/1"}},
            last_seen_at=now,
        )
        other_profile = CatalogEntry(
            id="f1",
            parent_id="",
            path="/a.mp4",
            name="a.mp4",
            kind="file",
            profile="work",
            size_bytes=2048,
            last_seen_at=now,
        )

        count = await self.repo.upsert_files([entry, other_profile])
        self.assertEqual(count, 2)

        updated = CatalogEntry(
            id="f1",
            parent_id="d1",
            path="/Movies/renamed.mp4",
            name="renamed.mp4",
            kind="file",
            profile="default",
            size_bytes=4096,
            hash="h1",
            source_url="https://example.com/1",
            last_seen_at=now + timedelta(minutes=1),
        )
        await self.repo.upsert_files([updated])

        loaded_default = await self.repo.get_file("f1", profile="default")
        loaded_work = await self.repo.get_file("f1", profile="work")
        assert loaded_default is not None and loaded_work is not None
        self.assertEqual(loaded_default.name, "renamed.mp4")
        self.assertEqual(loaded_default.size_bytes, 4096)
        self.assertEqual(loaded_work.size_bytes, 2048)

    async def test_mark_missing_trashed_respects_root_prefix(self):
        t0 = datetime(2026, 11, 28, 10, 0, tzinfo=UTC)
        t1 = datetime(2026, 11, 28, 11, 0, tzinfo=UTC)
        entries = [
            CatalogEntry(
                id="d1",
                parent_id="",
                path="/Movies",
                name="Movies",
                kind="folder",
                last_seen_at=t1,
            ),
            CatalogEntry(
                id="f1",
                parent_id="d1",
                path="/Movies/old.mp4",
                name="old.mp4",
                kind="file",
                last_seen_at=t0,
            ),
            CatalogEntry(
                id="f2",
                parent_id="d1",
                path="/Movies/new.mp4",
                name="new.mp4",
                kind="file",
                last_seen_at=t1,
            ),
            CatalogEntry(
                id="f3",
                parent_id="",
                path="/Other/keep.mp4",
                name="keep.mp4",
                kind="file",
                last_seen_at=t0,
            ),
        ]
        await self.repo.upsert_files(entries)

        marked = await self.repo.mark_missing_trashed(
            profile="default",
            root_path="/Movies",
            seen_before=t1,
        )
        self.assertEqual(marked, 1)

        f1 = await self.repo.get_file("f1")
        f2 = await self.repo.get_file("f2")
        f3 = await self.repo.get_file("f3")
        assert f1 is not None and f2 is not None and f3 is not None
        self.assertTrue(f1.trashed)
        self.assertFalse(f2.trashed)
        self.assertFalse(f3.trashed)

    async def test_search_url_duplicates_and_stats(self):
        now = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
        await self.repo.upsert_files(
            [
                CatalogEntry(
                    id="d1",
                    parent_id="",
                    path="/Pornhub",
                    name="Pornhub",
                    kind="folder",
                    last_seen_at=now,
                ),
                CatalogEntry(
                    id="f1",
                    parent_id="d1",
                    path="/Pornhub/clip_1.mp4",
                    name="clip_1.mp4",
                    kind="file",
                    size_bytes=1000,
                    hash="dup_hash",
                    source_url="https://example.com/v1",
                    last_seen_at=now,
                ),
                CatalogEntry(
                    id="f2",
                    parent_id="d1",
                    path="/Pornhub/clip_1_copy.mp4",
                    name="clip_1_copy.mp4",
                    kind="file",
                    size_bytes=1000,
                    hash="dup_hash",
                    source_url="https://example.com/v1",
                    last_seen_at=now,
                ),
                CatalogEntry(
                    id="f3",
                    parent_id="d1",
                    path="/Pornhub/deleted.mp4",
                    name="deleted.mp4",
                    kind="file",
                    size_bytes=500,
                    hash="dup_hash",
                    trashed=True,
                    last_seen_at=now,
                ),
            ]
        )

        hits = await self.repo.search("example.com/v1")
        self.assertEqual([item.id for item in hits], ["f1", "f2"])

        by_url = await self.repo.find_by_source_url("https://example.com/v1")
        self.assertEqual(len(by_url), 2)

        by_http = await self.repo.find_by_source_url("http://example.com/v1/")
        self.assertEqual(len(by_http), 2)

        dups_hash = await self.repo.find_duplicates(by="hash")
        self.assertEqual(list(dups_hash.keys()), ["dup_hash"])
        self.assertEqual([item.id for item in dups_hash["dup_hash"]], ["f1", "f2"])

        run = await self.repo.create_sync_run(profile="default", root_path="/")
        await self.repo.finish_sync_run(
            run.id,
            status="succeeded",
            scanned_files=2,
            scanned_folders=1,
            marked_trashed=1,
        )

        stats = await self.repo.get_stats(profile="default")
        self.assertEqual(stats.files, 2)
        self.assertEqual(stats.folders, 1)
        self.assertEqual(stats.trashed, 1)
        self.assertEqual(stats.total_bytes, 2000)
        assert stats.last_sync is not None
        self.assertEqual(stats.last_sync.id, run.id)

        fts_ids = await self.repo._search_fts_ids("clip_1", profile="default", limit=10)
        self.assertIn("f1", fts_ids)


if __name__ == "__main__":
    unittest.main()
