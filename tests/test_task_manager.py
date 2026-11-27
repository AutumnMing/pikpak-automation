"""TaskManager 单元测试."""

import asyncio
import tempfile
import unittest
from pathlib import Path
from typing import Any

from pikpak_automation.storage import Database, JobRepository
from pikpak_automation.tasks import JobStatus, TaskManager


class TaskManagerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        db_path = Path(self.temp.name) / "tasks.db"
        self.database = Database(f"sqlite+aiosqlite:///{db_path.as_posix()}")
        await self.database.init()
        self.repository = JobRepository(self.database.session_factory)

    async def asyncTearDown(self):
        await self.database.dispose()
        self.temp.cleanup()

    async def test_run_once_executes_handler(self):
        calls: list[dict[str, Any]] = []

        async def handler(payload: dict[str, Any], context: Any) -> dict[str, Any]:
            calls.append(payload)
            await context.report_progress(0.5, "half")
            return {"value": payload["value"]}

        manager = TaskManager(
            self.repository,
            {"test": handler},
            worker_count=1,
            poll_interval=0.01,
        )
        info = await manager.submit("test", {"value": 42})

        processed = await manager.run_once()

        self.assertEqual(processed, 1)
        self.assertEqual(calls, [{"value": 42}])
        result = await manager.get(info.id)
        assert result is not None
        self.assertEqual(result.status, JobStatus.SUCCEEDED)
        self.assertEqual(result.result, {"value": 42})
        self.assertEqual(result.progress, 1.0)

    async def test_retry_until_success(self):
        attempts = 0

        async def handler(payload: dict[str, Any], context: Any) -> dict[str, Any]:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise RuntimeError("first failure")
            return {"attempts": attempts}

        manager = TaskManager(
            self.repository,
            {"test": handler},
            worker_count=1,
            poll_interval=0.01,
        )
        info = await manager.submit("test", {}, max_attempts=2)

        processed = await manager.run_once()

        self.assertEqual(processed, 2)
        result = await manager.get(info.id)
        assert result is not None
        self.assertEqual(result.status, JobStatus.SUCCEEDED)
        self.assertEqual(result.attempts, 1)
        self.assertEqual(result.result, {"attempts": 2})

    async def test_unknown_kind_fails_without_retry(self):
        manager = TaskManager(
            self.repository,
            {},
            worker_count=1,
            poll_interval=0.01,
        )
        info = await manager.submit("missing", {})

        processed = await manager.run_once()

        self.assertEqual(processed, 1)
        result = await manager.get(info.id)
        assert result is not None
        self.assertEqual(result.status, JobStatus.FAILED)
        assert result.error is not None
        self.assertIn("未知任务类型", result.error)

    async def test_cancelled_job_is_not_executed(self):
        async def handler(payload: dict[str, Any], context: Any) -> dict[str, Any]:
            raise AssertionError("取消的任务不应执行")

        manager = TaskManager(
            self.repository,
            {"test": handler},
            worker_count=1,
            poll_interval=0.01,
        )
        info = await manager.submit("test", {})
        self.assertTrue(await manager.cancel(info.id))

        processed = await manager.run_once()

        self.assertEqual(processed, 0)
        result = await manager.get(info.id)
        assert result is not None
        self.assertEqual(result.status, JobStatus.CANCELLED)

    async def test_run_forever_processes_and_stops(self):
        async def handler(payload: dict[str, Any], context: Any) -> dict[str, Any]:
            return {"ok": True}

        manager = TaskManager(
            self.repository,
            {"test": handler},
            worker_count=1,
            poll_interval=0.01,
        )
        info = await manager.submit("test", {})

        worker_task = asyncio.create_task(manager.run_forever())
        try:
            for _ in range(100):
                result = await manager.get(info.id)
                if result is not None and result.status == JobStatus.SUCCEEDED:
                    break
                await asyncio.sleep(0.02)
        finally:
            await manager.stop()
            await asyncio.wait_for(worker_task, timeout=2)

        result = await manager.get(info.id)
        assert result is not None
        self.assertEqual(result.status, JobStatus.SUCCEEDED)

    async def test_exponential_backoff_defers_retry_in_worker(self):
        async def failing_handler(payload: dict[str, Any], context: Any) -> dict[str, Any]:
            raise RuntimeError("transient")

        manager = TaskManager(
            self.repository,
            {"test": failing_handler},
            worker_count=1,
            poll_interval=0.01,
            retry_base_delay=30.0,
            retry_max_delay=120.0,
        )
        self.assertEqual(manager._compute_retry_delay(0), 30.0)
        self.assertEqual(manager._compute_retry_delay(1), 60.0)
        self.assertEqual(manager._compute_retry_delay(2), 120.0)
        self.assertEqual(manager._compute_retry_delay(5), 120.0)

        info = await manager.submit("test", {}, max_attempts=2)
        worker_task = asyncio.create_task(manager.run_forever())
        try:
            for _ in range(100):
                current = await manager.get(info.id)
                if current is not None and current.attempts >= 1:
                    break
                await asyncio.sleep(0.02)
        finally:
            await manager.stop()
            await asyncio.wait_for(worker_task, timeout=2)

        current = await manager.get(info.id)
        assert current is not None
        self.assertEqual(current.status, JobStatus.PENDING)
        self.assertEqual(current.attempts, 1)
        self.assertIsNotNone(current.next_run_at)


if __name__ == "__main__":
    unittest.main()
