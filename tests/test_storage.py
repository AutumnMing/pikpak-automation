"""存储层单元测试."""

import asyncio
import tempfile
import unittest
from pathlib import Path

from sqlalchemy import text

from pikpak_automation.storage import Database, JobRepository


class StorageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.database = Database("sqlite+aiosqlite:///:memory:")
        await self.database.init()
        self.repository = JobRepository(self.database.session_factory)

    async def asyncTearDown(self):
        await self.database.dispose()

    async def test_create_and_get(self):
        job = await self.repository.create(
            "upload",
            {"path": "a.txt"},
            max_attempts=2,
        )

        self.assertEqual(job.status, "pending")
        self.assertEqual(job.kind, "upload")
        self.assertEqual(job.payload, {"path": "a.txt"})
        self.assertEqual(job.max_attempts, 2)
        loaded = await self.repository.get(job.id)
        assert loaded is not None
        self.assertEqual(loaded.id, job.id)

    async def test_claim_next_and_progress(self):
        job = await self.repository.create("upload", {"value": 1})

        claimed = await self.repository.claim_next()

        assert claimed is not None
        self.assertEqual(claimed.id, job.id)
        self.assertEqual(claimed.status, "running")
        self.assertIsNone(await self.repository.claim_next())

        await self.repository.update_progress(job.id, 0.5, message="half")
        current = await self.repository.get(job.id)
        assert current is not None
        self.assertEqual(current.progress, 0.5)
        self.assertEqual(current.message, "half")

        await self.repository.mark_succeeded(job.id, {"ok": True})
        current = await self.repository.get(job.id)
        assert current is not None
        self.assertEqual(current.status, "succeeded")
        self.assertEqual(current.progress, 1.0)
        self.assertEqual(current.result, {"ok": True})

    async def test_mark_failed_retries_then_fails(self):
        job = await self.repository.create("upload", {}, max_attempts=2)
        await self.repository.claim_next()

        retried = await self.repository.mark_failed(job.id, "first")
        self.assertTrue(retried)
        current = await self.repository.get(job.id)
        assert current is not None
        self.assertEqual(current.status, "pending")
        self.assertEqual(current.attempts, 1)
        self.assertEqual(current.error, "first")

        await self.repository.claim_next()
        retried = await self.repository.mark_failed(job.id, "second")
        self.assertFalse(retried)
        current = await self.repository.get(job.id)
        assert current is not None
        self.assertEqual(current.status, "failed")
        self.assertEqual(current.attempts, 2)
        self.assertEqual(current.error, "second")

    async def test_cancel_and_is_cancelled(self):
        job = await self.repository.create("download", {"file_id": "f1"})

        self.assertTrue(await self.repository.cancel(job.id))
        self.assertTrue(await self.repository.is_cancelled(job.id))
        current = await self.repository.get(job.id)
        assert current is not None
        self.assertEqual(current.status, "cancelled")
        self.assertFalse(await self.repository.cancel(job.id))

    async def test_recover_running(self):
        job = await self.repository.create("upload", {})
        await self.repository.claim_next()

        recovered = await self.repository.recover_running()

        self.assertEqual(recovered, 1)
        current = await self.repository.get(job.id)
        assert current is not None
        self.assertEqual(current.status, "pending")
        self.assertIsNone(current.started_at)

    async def test_list_jobs_filters(self):
        upload = await self.repository.create("upload", {})
        download = await self.repository.create("download", {})
        await self.repository.cancel(download.id)

        uploads = await self.repository.list_jobs(kind="upload")
        cancelled = await self.repository.list_jobs(status="cancelled")

        self.assertEqual([job.id for job in uploads], [upload.id])
        self.assertEqual([job.id for job in cancelled], [download.id])
        self.assertEqual(len(await self.repository.list_jobs(limit=1)), 1)

    async def test_schedule_crud(self):
        schedule = await self.repository.create_schedule(
            "daily",
            "upload",
            "0 3 * * *",
            {"path": "a.txt"},
        )

        self.assertEqual(schedule.id, "daily")
        self.assertTrue(schedule.enabled)
        loaded = await self.repository.get_schedule("daily")
        assert loaded is not None
        self.assertEqual(loaded.kind, "upload")
        self.assertEqual(loaded.payload, {"path": "a.txt"})
        self.assertEqual(
            [item.id for item in await self.repository.list_schedules()],
            ["daily"],
        )
        self.assertEqual(
            [item.id for item in await self.repository.list_schedules(enabled=True)],
            ["daily"],
        )
        self.assertTrue(await self.repository.delete_schedule("daily"))
        self.assertIsNone(await self.repository.get_schedule("daily"))
        self.assertFalse(await self.repository.delete_schedule("daily"))

    async def test_duplicate_schedule_rejected(self):
        await self.repository.create_schedule("daily", "upload", "0 3 * * *", {})

        with self.assertRaises(ValueError):
            await self.repository.create_schedule("daily", "upload", "0 4 * * *", {})

    async def test_schedule_enabled_filter(self):
        await self.repository.create_schedule("enabled", "upload", "0 3 * * *", {})
        await self.repository.create_schedule(
            "disabled",
            "download",
            "0 4 * * *",
            {},
            enabled=False,
        )

        enabled = await self.repository.list_schedules(enabled=True)
        disabled = await self.repository.list_schedules(enabled=False)

        self.assertEqual([item.id for item in enabled], ["enabled"])
        self.assertEqual([item.id for item in disabled], ["disabled"])

    async def test_retry_delay_defers_claim_and_set_schedule_enabled(self):
        job = await self.repository.create("upload", {}, max_attempts=3)
        await self.repository.claim_next()

        self.assertTrue(await self.repository.mark_failed(job.id, "temp", retry_delay=60.0))
        self.assertIsNone(await self.repository.claim_next())
        deferred = await self.repository.get(job.id)
        assert deferred is not None
        self.assertIsNotNone(deferred.next_run_at)

        await self.repository.create_schedule("s1", "upload", "0 3 * * *", {})
        updated = await self.repository.set_schedule_enabled("s1", False)
        assert updated is not None
        self.assertFalse(updated.enabled)
        self.assertIsNone(await self.repository.set_schedule_enabled("missing", True))


class FileSqliteConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    async def test_file_sqlite_enables_wal_and_busy_timeout(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "wal.db"
            database = Database(f"sqlite+aiosqlite:///{db_path.as_posix()}")
            try:
                await database.init()
                async with database.session() as session:
                    journal_mode = str(
                        (await session.execute(text("PRAGMA journal_mode"))).scalar_one()
                    )
                    busy_timeout = int(
                        (await session.execute(text("PRAGMA busy_timeout"))).scalar_one()
                    )
                self.assertEqual(journal_mode.lower(), "wal")
                self.assertEqual(busy_timeout, 5000)
            finally:
                await database.dispose()

    async def test_concurrent_init_on_fresh_file_db(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "concurrent.db"
            url = f"sqlite+aiosqlite:///{db_path.as_posix()}"
            databases = [Database(url) for _ in range(4)]
            try:
                await asyncio.gather(*(db.init() for db in databases))
                repo = JobRepository(databases[0].session_factory)
                job = await repo.create("upload", {"path": "a.txt"})
                self.assertIsNotNone(await repo.get(job.id))
            finally:
                await asyncio.gather(*(db.dispose() for db in databases))

    async def test_init_adds_next_run_at_to_legacy_jobs_table(self):
        import sqlite3

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "legacy.db"
            conn = sqlite3.connect(db_path)
            conn.execute(
                "CREATE TABLE jobs ("
                "id VARCHAR(36) PRIMARY KEY, kind VARCHAR(50) NOT NULL, "
                "status VARCHAR(20) NOT NULL, payload JSON NOT NULL, "
                "result JSON, error TEXT, message TEXT, progress FLOAT NOT NULL, "
                "attempts INTEGER NOT NULL, max_attempts INTEGER NOT NULL, "
                "created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL, "
                "started_at DATETIME, finished_at DATETIME)"
            )
            conn.commit()
            conn.close()

            database = Database(f"sqlite+aiosqlite:///{db_path.as_posix()}")
            try:
                await database.init()
                async with database.session() as session:
                    cols = [
                        row[1]
                        for row in (await session.execute(text("PRAGMA table_info(jobs)"))).all()
                    ]
                self.assertIn("next_run_at", cols)
            finally:
                await database.dispose()


if __name__ == "__main__":
    unittest.main()
