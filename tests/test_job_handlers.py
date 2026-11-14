"""内置任务处理器测试."""

import unittest
from pathlib import Path
from typing import cast
from unittest.mock import MagicMock

from pikpak_automation.adapters.pikpak.models import UploadResult
from pikpak_automation.core.config import Settings
from pikpak_automation.services.transfer_service import TransferService
from pikpak_automation.tasks import JobContext, build_builtin_handlers


class FakeContext(JobContext):
    def __init__(self) -> None:
        self.progress: list[tuple[float, str | None]] = []
        self.cancelled_flag = False

    async def report_progress(
        self,
        progress: float,
        message: str | None = None,
    ) -> None:
        self.progress.append((progress, message))

    async def cancelled(self) -> bool:
        return self.cancelled_flag


class HandlerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.service = MagicMock(spec=TransferService)
        self.handlers = build_builtin_handlers(
            Settings(),
            service_factory=lambda: cast(TransferService, self.service),
        )
        self.context = FakeContext()

    async def test_upload_handler(self):
        self.service.upload.return_value = UploadResult(file_id="f1", name="a.txt")

        result = await self.handlers["upload"](
            {"path": "a.txt", "parent_id": "p1"},
            self.context,
        )

        self.assertEqual(result["file_id"], "f1")
        self.assertEqual(self.context.progress[0][0], 0.05)
        self.assertEqual(self.context.progress[-1][0], 1.0)
        self.service.upload.assert_called_once()
        args, kwargs = self.service.upload.call_args
        self.assertEqual(args[0], Path("a.txt"))
        self.assertEqual(kwargs["parent_id"], "p1")
        self.assertTrue(kwargs["wait"])

    async def test_download_handler(self):
        self.service.download.return_value = [Path("a.txt")]

        result = await self.handlers["download"](
            {"file_id": "f1", "output": "a.txt"},
            self.context,
        )

        self.assertEqual(result, {"paths": ["a.txt"]})
        self.assertEqual(self.context.progress[-1][0], 1.0)
        self.service.download.assert_called_once()

    async def test_cancelled_handler_does_not_call_service(self):
        self.context.cancelled_flag = True

        result = await self.handlers["upload"]({"path": "a.txt"}, self.context)

        self.assertEqual(result, {"cancelled": True})
        self.service.upload.assert_not_called()

    async def test_missing_path_raises(self):
        with self.assertRaises(ValueError):
            await self.handlers["upload"]({}, self.context)


if __name__ == "__main__":
    unittest.main()
