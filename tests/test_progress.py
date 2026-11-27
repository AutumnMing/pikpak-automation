"""CLI 进度输出解析测试."""

import unittest

from pikpak_automation.adapters.pikpak.client import PikPakClient
from pikpak_automation.adapters.pikpak.executor import CommandExecutor
from pikpak_automation.adapters.pikpak.progress import parse_progress_line


class ProgressParseTests(unittest.TestCase):
    def test_parse_percent_bar(self):
        update = parse_progress_line("  12.50% [===>-----] 1.2 GiB/9.8 GiB 3.4 MiB/s ETA 2m")
        self.assertIsNotNone(update)
        assert update is not None
        self.assertAlmostEqual(update.progress, 0.125)

    def test_parse_complete_bar(self):
        update = parse_progress_line("100% [==========] 9.8 GiB/9.8 GiB")
        assert update is not None
        self.assertEqual(update.progress, 1.0)

    def test_strip_ansi_codes(self):
        update = parse_progress_line("\x1b[32m 40%\x1b[0m [====>] ")
        assert update is not None
        self.assertAlmostEqual(update.progress, 0.4)

    def test_parse_phase_message_without_percent(self):
        update = parse_progress_line("Downloading movie.mp4...")
        assert update is not None
        self.assertEqual(update.progress, 0.0)
        self.assertEqual(update.message, "movie.mp4")

    def test_ignore_plain_text(self):
        self.assertIsNone(parse_progress_line("Uploaded: a.txt (ID: f1)"))
        self.assertIsNone(parse_progress_line(""))
        self.assertIsNone(parse_progress_line("ETA 2m10s"))

    def test_ignore_out_of_range_percent(self):
        self.assertIsNone(parse_progress_line("101% [====]"))

    def test_parse_real_conpty_progress_line_with_osc(self):
        line = (
            "\x1b]0;pikpak.exe\x07"
            "movie.mp4 1.58 MiB / 469.44 MiB [>_______] 0.34% 161.96 KiB/s ETA 49m18s"
        )
        update = parse_progress_line(line)
        assert update is not None
        self.assertAlmostEqual(update.progress, 0.0034)

    def test_parse_upload_result_with_pty_multiline_json(self):
        client = PikPakClient(CommandExecutor())
        raw = (
            "\x1b[?25lUploading a.bin 50.00%\n"
            "{\n"
            '  "file_id": "f123",\n'
            '  "name": "a.bin"\n'
            "}\n"
            "\x1b[?25h"
        )
        result = client.parse_upload_result(raw)
        self.assertEqual(result.file_id, "f123")
        self.assertEqual(result.name, "a.bin")


if __name__ == "__main__":
    unittest.main()
