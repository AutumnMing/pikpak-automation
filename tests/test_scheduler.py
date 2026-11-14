"""JobScheduler 单元测试."""

import unittest
from typing import cast
from unittest.mock import AsyncMock

from pikpak_automation.tasks import JobScheduler, TaskManager, validate_cron


class SchedulerTests(unittest.IsolatedAsyncioTestCase):
    def test_validate_cron(self):
        validate_cron("0 3 * * *")

        with self.assertRaises(ValueError):
            validate_cron("not-a-cron")

    async def test_submit_creates_job(self):
        manager = AsyncMock(spec=TaskManager)
        scheduler = JobScheduler(cast(TaskManager, manager))

        await scheduler._submit("upload", {"path": "a.txt"})

        manager.submit.assert_awaited_once_with("upload", {"path": "a.txt"})

    async def test_add_cron_job(self):
        manager = cast(TaskManager, AsyncMock(spec=TaskManager))
        scheduler = JobScheduler(manager)
        scheduler.start()
        try:
            scheduler.add_cron_job(
                job_id="daily",
                kind="upload",
                payload={"path": "a.txt"},
                cron="0 3 * * *",
            )

            job = scheduler.get_job("daily")

            assert job is not None
            self.assertEqual(job.id, "daily")
        finally:
            scheduler.shutdown(wait=False)


if __name__ == "__main__":
    unittest.main()
