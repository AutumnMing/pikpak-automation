"""TransferService 流式传输测试."""

import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from pikpak_automation.adapters.pikpak.client import PikPakClient, PikPakError
from pikpak_automation.adapters.pikpak.executor import StreamEvent
from pikpak_automation.adapters.pikpak.models import UploadResult
from pikpak_automation.adapters.pikpak.progress import ProgressUpdate
from pikpak_automation.services.transfer_service import TransferCancelled, TransferService


class FakeStream:
    """按预设事件逐条返回的假命令流."""

    def __init__(self, events: list[StreamEvent], returncode: int = 0) -> None:
        self._events = list(events)
        self._returncode = returncode
        self.closed = False
        self._ended = False

    def read_event(self, timeout: float | None = None) -> StreamEvent | None:
        if self._events:
            return self._events.pop(0)
        self._ended = True
        return None

    @property
    def ended(self) -> bool:
        return self._ended

    def wait(self, timeout: float | None = None) -> int:
        return self._returncode

    def close(self) -> None:
        self.closed = True
        self._ended = True


def _service(stream: FakeStream) -> tuple[TransferService, MagicMock]:
    client = MagicMock(spec=PikPakClient)
    client.upload_stream.return_value = stream
    client.download_stream.return_value = stream
    client.parse_upload_result.return_value = UploadResult(file_id="f1", name="a.txt")
    client.error_from_output.side_effect = lambda stdout, stderr, code: PikPakError(
        stderr or "boom", returncode=code
    )
    return TransferService(client), client


class UploadStreamTests(unittest.TestCase):
    def test_parses_progress_and_result(self):
        stream = FakeStream(
            [
                StreamEvent(stream="stderr", text="10% [==>] 1/10 GiB"),
                StreamEvent(stream="stderr", text="55.5% [=====>] 5/10 GiB"),
                StreamEvent(stream="stdout", text='{"file_id": "f1", "name": "a.txt"}'),
            ]
        )
        service, client = _service(stream)
        updates: list[ProgressUpdate] = []

        result = service.upload_with_progress(
            "a.txt",
            on_progress=updates.append,
        )

        self.assertEqual(result.file_id, "f1")
        self.assertTrue(stream.closed)
        self.assertGreaterEqual(len(updates), 2)
        self.assertAlmostEqual(updates[0].progress, 0.1)
        self.assertAlmostEqual(updates[1].progress, 0.555)
        client.parse_upload_result.assert_called_once_with('{"file_id": "f1", "name": "a.txt"}')

    def test_cancel_event_stops_transfer(self):
        stream = FakeStream([StreamEvent(stream="stderr", text="10% [==>]")])
        service, _ = _service(stream)
        cancel = threading.Event()
        cancel.set()

        with self.assertRaises(TransferCancelled):
            service.upload_with_progress("a.txt", cancel_event=cancel)

        self.assertTrue(stream.closed)

    def test_nonzero_exit_raises_error(self):
        stream = FakeStream(
            [StreamEvent(stream="stderr", text='{"error": {"message": "quota"}}')],
            returncode=1,
        )
        service, client = _service(stream)

        with self.assertRaises(PikPakError):
            service.upload_with_progress("a.txt")

        client.error_from_output.assert_called_once()


class DownloadStreamTests(unittest.TestCase):
    def test_returns_output_path(self):
        stream = FakeStream(
            [
                StreamEvent(stream="stderr", text="Downloading a.txt..."),
                StreamEvent(stream="stderr", text="100% [=====]"),
            ]
        )
        service, client = _service(stream)

        paths = service.download_with_progress("f1", output=Path("a.txt"))

        self.assertEqual(paths, [Path("a.txt")])
        client.download_stream.assert_called_once()
        self.assertTrue(stream.closed)

    def test_cancel_event_stops_transfer(self):
        stream = FakeStream([StreamEvent(stream="stderr", text="20% [===>]")])
        service, _ = _service(stream)
        cancel = threading.Event()
        cancel.set()

        with self.assertRaises(TransferCancelled):
            service.download_with_progress("f1", output="a.txt", cancel_event=cancel)


if __name__ == "__main__":
    unittest.main()
