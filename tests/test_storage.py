"""存储层单元测试."""

import unittest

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


if __name__ == "__main__":
    unittest.main()
