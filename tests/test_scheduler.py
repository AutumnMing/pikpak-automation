"""JobScheduler 单元测试."""

import unittest
from typing import cast
from unittest.mock import AsyncMock

from pikpak_automation.tasks import JobScheduler, TaskManager


class SchedulerTests(unittest.IsolatedAsyncioTestCase):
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
