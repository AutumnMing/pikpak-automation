"""内置任务处理器测试."""

import threading
import unittest
from pathlib import Path
from typing import cast
from unittest.mock import MagicMock

from pikpak_automation.adapters.pikpak.client import PikPakError
from pikpak_automation.adapters.pikpak.models import UploadResult
from pikpak_automation.adapters.pikpak.progress import ProgressUpdate
from pikpak_automation.core.config import Settings
from pikpak_automation.services.transfer_service import TransferCancelled, TransferService
from pikpak_automation.tasks import JobContext, build_builtin_handlers


class FakeContext(JobContext):
    def __init__(self) -> None:
        self.progress: list[tuple[float, str | None]] = []
        self.cancelled_flag = False
        self.cancel_checks = 0

    async def report_progress(
        self,
        progress: float,
        message: str | None = None,
    ) -> None:
        self.progress.append((progress, message))

    async def cancelled(self) -> bool:
        self.cancel_checks += 1
        return self.cancelled_flag


class HandlerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.service = MagicMock(spec=TransferService)
        self.handlers = build_builtin_handlers(
            Settings(),
            service_factory=lambda: cast(TransferService, self.service),
        )
        self.context = FakeContext()

    async def test_upload_handler_reports_stream_progress(self):
        def fake_upload(path, **kwargs):
            kwargs["on_progress"](ProgressUpdate(progress=0.42, message="a.txt"))
            return UploadResult(file_id="f1", name="a.txt")

        self.service.upload_with_progress.side_effect = fake_upload

        result = await self.handlers["upload"](
            {"path": "a.txt", "parent_id": "p1"},
            self.context,
        )

        self.assertEqual(result["file_id"], "f1")
        self.assertEqual(self.context.progress[0], (0.0, "开始上传"))
        self.assertIn((0.42, "上传中 42%"), self.context.progress)
        self.assertEqual(self.context.progress[-1], (1.0, "上传完成"))
        args, kwargs = self.service.upload_with_progress.call_args
        self.assertEqual(args[0], Path("a.txt"))
        self.assertEqual(kwargs["parent_id"], "p1")
        self.assertTrue(kwargs["wait"])

    async def test_download_handler_reports_stream_progress(self):
        def fake_download(file_id, **kwargs):
            kwargs["on_progress"](ProgressUpdate(progress=0.5, message=None))
            return [Path("a.txt")]

        self.service.download_with_progress.side_effect = fake_download

        result = await self.handlers["download"](
            {"file_id": "f1", "output": "a.txt"},
            self.context,
        )

        self.assertEqual(result, {"paths": ["a.txt"]})
        self.assertIn((0.5, "下载中 50%"), self.context.progress)
        self.assertEqual(self.context.progress[-1], (1.0, "下载完成"))

    async def test_cancelled_before_start_does_not_call_service(self):
        self.context.cancelled_flag = True

        result = await self.handlers["upload"]({"path": "a.txt"}, self.context)

        self.assertEqual(result, {"cancelled": True})
        self.service.upload_with_progress.assert_not_called()

    async def test_transfer_failure_propagates(self):
        self.service.upload_with_progress.side_effect = PikPakError("boom")

        with self.assertRaises(PikPakError):
            await self.handlers["upload"]({"path": "a.txt"}, self.context)

    async def test_missing_path_raises(self):
        with self.assertRaises(ValueError):
            await self.handlers["upload"]({}, self.context)


class SlowCancelContext(FakeContext):
    """第一次检查返回未取消, 之后返回已取消."""

    async def cancelled(self) -> bool:
        self.cancel_checks += 1
        return self.cancel_checks > 1


class CancelWatcherTests(unittest.IsolatedAsyncioTestCase):
    async def test_watcher_sets_cancel_event(self):
        context = SlowCancelContext()
        seen = threading.Event()

        def fake_upload(path, **kwargs):
            if kwargs["cancel_event"].wait(timeout=3):
                seen.set()
            raise TransferCancelled("上传已取消")

        service = MagicMock(spec=TransferService)
        service.upload_with_progress.side_effect = fake_upload
        handlers = build_builtin_handlers(
            Settings(),
            service_factory=lambda: cast(TransferService, service),
        )

        result = await handlers["upload"]({"path": "a.txt"}, context)

        self.assertEqual(result, {"cancelled": True})
        self.assertTrue(seen.is_set())


if __name__ == "__main__":
    unittest.main()
