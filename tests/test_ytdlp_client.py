"""yt-dlp 适配层单元测试."""

from __future__ import annotations

import asyncio
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from pikpak_automation.adapters.ytdlp import (
    YtDlpClient,
    YtDlpEntry,
    YtDlpError,
    YtDlpNotFoundError,
    YtDlpTimeoutError,
    YtDlpVideoDetail,
    parse_detail_lines,
    parse_jsonl_lines,
)


class ParseJsonlLinesTests(unittest.TestCase):
    def test_parses_valid_lines_filters_noise_and_deduplicates(self):
        lines = [
            "WARNING: [PornHub] Falling back to generic",
            "",
            "not json at all",
            '{"platform": "PornHub", "video_id": "ph1", "title": "First", "webpage_url": "https://pornhub.com/1"}',
            '{"platform": "PornHub", "video_id": "ph1", "title": "Dup", "webpage_url": "https://pornhub.com/1"}',
            '{"platform": "NA", "video_id": null, "title": "Second", "webpage_url": "https://pornhub.com/2"}',
            '{"platform": "PornHub", "video_id": "ph3", "title": "NoURL", "webpage_url": "NA"}',
        ]
        entries = parse_jsonl_lines(lines)

        self.assertEqual(
            entries,
            [
                YtDlpEntry(
                    platform="pornhub",
                    video_id="ph1",
                    title="First",
                    webpage_url="https://pornhub.com/1",
                ),
                YtDlpEntry(
                    platform="unknown",
                    video_id="",
                    title="Second",
                    webpage_url="https://pornhub.com/2",
                ),
            ],
        )


class YtDlpClientTests(unittest.TestCase):
    def test_resolve_explicit_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "yt-dlp.exe"
            exe.write_text("", encoding="utf-8")
            client = YtDlpClient(executable=exe)
            self.assertEqual(client.resolve_executable(), str(exe))

    def test_resolve_missing_raises(self):
        client = YtDlpClient(executable="nonexistent-yt-dlp-binary")
        with patch("shutil.which", return_value=None), self.assertRaises(YtDlpNotFoundError):
            client.resolve_executable()

    def test_build_flat_args(self):
        client = YtDlpClient(executable="yt-dlp")
        with patch("shutil.which", return_value="C:/bin/yt-dlp.exe"):
            args = client.build_flat_args(
                "https://www.pornhub.com/model/anastangel/videos",
                limit=15,
                extra_args=["--sleep-requests", "2"],
            )

        self.assertEqual(args[0], "C:/bin/yt-dlp.exe")
        self.assertIn("--flat-playlist", args)
        self.assertIn("--ignore-errors", args)
        self.assertIn("--encoding", args)
        self.assertIn("utf-8", args)
        self.assertEqual(
            args[-3:],
            ["--sleep-requests", "2", "https://www.pornhub.com/model/anastangel/videos"],
        )
        self.assertIn("--playlist-end", args)
        idx = args.index("--playlist-end")
        self.assertEqual(args[idx + 1], "15")

    def test_fetch_playlist_success_and_partial_errors(self):
        client = YtDlpClient(executable="yt-dlp")
        stdout = '{"platform":"PornHub","video_id":"v1","title":"V1","webpage_url":"https://pornhub.com/v1"}\n'
        completed = SimpleNamespace(returncode=1, stdout=stdout, stderr="ERROR: video unavailable")

        with (
            patch("shutil.which", return_value="yt-dlp"),
            patch("subprocess.run", return_value=completed),
        ):
            entries = client.fetch_playlist("https://www.pornhub.com/model/anastangel/videos")

        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].video_id, "v1")

    def test_fetch_playlist_failure_without_entries_raises(self):
        client = YtDlpClient(executable="yt-dlp")
        completed = SimpleNamespace(returncode=1, stdout="", stderr="HTTP Error 429")

        with (
            patch("shutil.which", return_value="yt-dlp"),
            patch("subprocess.run", return_value=completed),
            self.assertRaises(YtDlpError),
        ):
            client.fetch_playlist("https://www.pornhub.com/model/anastangel/videos")

    def test_fetch_playlist_timeout_raises(self):
        client = YtDlpClient(executable="yt-dlp", timeout=5.0)
        with (
            patch("shutil.which", return_value="yt-dlp"),
            patch("subprocess.run", side_effect=subprocess.TimeoutExpired("yt-dlp", 5.0)),
            self.assertRaises(YtDlpTimeoutError),
        ):
            client.fetch_playlist("https://www.pornhub.com/model/anastangel/videos")


class YtDlpClientAsyncTests(unittest.IsolatedAsyncioTestCase):
    async def test_afetch_playlist_success(self):
        client = YtDlpClient(executable="yt-dlp")
        proc = SimpleNamespace(
            returncode=0,
            communicate=AsyncMock(
                return_value=(
                    b'{"platform":"XVideos","video_id":"x1","title":"Demo","webpage_url":"https://xvideos.com/x1"}\n',
                    b"",
                )
            ),
        )
        with (
            patch("shutil.which", return_value="yt-dlp"),
            patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc)),
        ):
            entries = await client.afetch_playlist("https://www.xvideos.com/models/demo")

        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].platform, "xvideos")
        self.assertEqual(entries[0].webpage_url, "https://xvideos.com/x1")

    async def test_afetch_playlist_timeout_terminates_process(self):
        client = YtDlpClient(executable="yt-dlp", timeout=0.01)

        async def slow_communicate():
            await asyncio.sleep(1.0)
            return b"", b""

        proc = SimpleNamespace(
            returncode=None,
            communicate=slow_communicate,
            terminate=lambda: None,
            kill=lambda: None,
            wait=AsyncMock(return_value=0),
        )
        with (
            patch("shutil.which", return_value="yt-dlp"),
            patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc)),
            self.assertRaises(YtDlpTimeoutError),
        ):
            await client.afetch_playlist("https://www.xvideos.com/models/demo")

    async def test_afetch_video_detail_and_update_self(self):
        detail_json = (
            b'{"platform": "PornHub", "video_id": "ph1", "title": "Demo", '
            b'"webpage_url": "https://pornhub.com/v1", "uploader": "anastangel", '
            b'"upload_date": "20261201", "duration": 300, "view_count": 1200, '
            b'"like_count": 60, "comment_count": 5, "tags": ["a", "b"], '
            b'"categories": ["cat"], "thumbnail": "https://img/1.jpg"}\n'
        )
        client = YtDlpClient(executable="yt-dlp")
        proc_detail = SimpleNamespace(
            returncode=0,
            communicate=AsyncMock(return_value=(detail_json, b"")),
        )
        with (
            patch("shutil.which", return_value="yt-dlp"),
            patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc_detail)),
        ):
            detail = await client.afetch_video_detail("https://pornhub.com/v1")

        self.assertEqual(
            detail,
            YtDlpVideoDetail(
                platform="pornhub",
                video_id="ph1",
                title="Demo",
                webpage_url="https://pornhub.com/v1",
                uploader="anastangel",
                upload_date="20261201",
                duration=300,
                view_count=1200,
                like_count=60,
                comment_count=5,
                tags=["a", "b"],
                categories=["cat"],
                thumbnail="https://img/1.jpg",
            ),
        )
        self.assertEqual(parse_detail_lines(["not json"]), [])

        proc_update = SimpleNamespace(
            returncode=0,
            communicate=AsyncMock(return_value=(b"yt-dlp is up to date\n", b"")),
        )
        with (
            patch("shutil.which", return_value="yt-dlp"),
            patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc_update)),
        ):
            out = await client.aupdate_self()
        self.assertIn("up to date", out)


if __name__ == "__main__":
    unittest.main()
