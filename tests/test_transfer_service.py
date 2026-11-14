"""TransferService 单元测试."""

import unittest
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

from pikpak_automation.adapters.pikpak.client import PikPakClient
from pikpak_automation.adapters.pikpak.models import UploadResult
from pikpak_automation.services.transfer_service import TransferService


class TransferServiceTests(unittest.TestCase):
    def setUp(self):
        self.client: Any = MagicMock(spec=PikPakClient)
        self.service = TransferService(self.client)

    def test_upload_delegates(self):
        self.client.upload.return_value = UploadResult(file_id="f1", name="movie.mp4")

        result = self.service.upload(
            Path("movie.mp4"),
            parent_id="p1",
            name="remote.mp4",
            wait=True,
            parallel=4,
            part_size="8MB",
            timeout=120,
        )

        self.assertEqual(result.file_id, "f1")
        self.client.upload.assert_called_once_with(
            Path("movie.mp4"),
            parent_id="p1",
            name="remote.mp4",
            wait=True,
            parallel=4,
            part_size="8MB",
            timeout=120,
        )

    def test_download_delegates(self):
        self.client.download.return_value = [Path("movie.mp4")]

        paths = self.service.download(
            "f1",
            output="movie.mp4",
            parallel=4,
            timeout=60,
        )

        self.assertEqual(paths, [Path("movie.mp4")])
        self.client.download.assert_called_once_with(
            "f1",
            output="movie.mp4",
            parallel=4,
            timeout=60,
        )

    def test_url_helpers_delegate(self):
        self.client.download_urls.return_value = ["https://a"]
        self.client.play_url.return_value = "https://play"

        self.assertEqual(self.service.download_urls(["f1", "f2"]), ["https://a"])
        self.assertEqual(self.service.play_url("f1"), "https://play")
        self.client.download_urls.assert_called_once_with(["f1", "f2"], timeout=None)
        self.client.play_url.assert_called_once_with("f1")


if __name__ == "__main__":
    unittest.main()
