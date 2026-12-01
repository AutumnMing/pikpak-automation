"""批量导入(parse_import_lines / task import / task_import 任务处理器)测试."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from typer.testing import CliRunner

from pikpak_automation.adapters.pikpak.client import PikPakClient
from pikpak_automation.cli.main import app
from pikpak_automation.core.config import Settings
from pikpak_automation.services.library_service import LibraryService, parse_import_lines
from pikpak_automation.tasks import JobContext, build_builtin_handlers

SAMPLE = """\ufeff# 注释
https://www.pornhub.com/view_video.php?viewkey=1\tmodel-a

https://www.pornhub.com/view_video.php?viewkey=2   model-b
magnet:?xt=urn:btih:abc
"""


def _lib(client: Any = None, repo: Any = None) -> LibraryService:
    client = client or MagicMock(spec=PikPakClient)
    client.add_cloud_task.return_value = {"task_id": "t"}
    service = LibraryService(client, repo)
    files: Any = MagicMock()
    files.ensure_folder_path.side_effect = lambda path: f"id:{path}"
    service._files = files
    return service


class ParseTests(unittest.TestCase):
    def test_parse_with_root_author_and_default(self):
        items = parse_import_lines(SAMPLE, root="/Pornhub", default_author="misc")
        self.assertEqual(
            [t for _, t in items], ["/Pornhub/model-a", "/Pornhub/model-b", "/Pornhub/misc"]
        )
        self.assertTrue(items[2][0].startswith("magnet:"))

    def test_parse_no_root_no_author_targets_root(self):
        self.assertEqual(parse_import_lines("https://a/1\n"), [("https://a/1", None)])

    def test_author_path_chars_are_sanitized(self):
        items = parse_import_lines("https://a/1 a/b\\c", root="/Y")
        self.assertEqual(items[0][1], "/Y/a_b_c")

    def test_invalid_line_reports_number(self):
        with self.assertRaisesRegex(ValueError, "第 2 行"):
            parse_import_lines("https://ok/1\nnot-a-link x\n")


class AddManyHooksTests(unittest.IsolatedAsyncioTestCase):
    async def test_progress_and_cancel(self):
        service = _lib()
        seen: list[tuple[int, int]] = []

        async def progress(done: int, total: int) -> None:
            seen.append((done, total))

        cancel = AsyncMock(side_effect=[False, True])
        outcomes = await service.add_many(
            [("https://a/1", None), ("https://a/2", None), ("https://a/3", None)],
            skip_existing=False,
            on_progress=progress,
            cancel_check=cancel,
        )
        self.assertEqual(len(outcomes), 1)
        self.assertEqual(seen, [(0, 3)])


class HandlerTests(unittest.IsolatedAsyncioTestCase):
    def _ctx(self, cancelled: bool = False) -> JobContext:
        return JobContext("j1", AsyncMock(), AsyncMock(return_value=cancelled))

    async def test_task_import_handler_counts(self):
        repo = MagicMock()
        repo.find_by_source_url = AsyncMock(side_effect=[[], [SimpleNamespace(path="/P/m/x.mp4")]])
        service = _lib(repo=repo)
        handlers = build_builtin_handlers(
            Settings(), library_service_factory=lambda profile: service
        )
        result = await handlers["task_import"](
            {
                "items": [
                    {"url": "https://a/1", "to": "/P/m"},
                    {"url": "https://a/2", "to": "/P/m"},
                ],
                "skip_existing": True,
            },
            self._ctx(),
        )
        self.assertEqual((result["added"], result["skipped"], result["failed"]), (1, 1, 0))

    async def test_task_import_handler_validates_payload(self):
        handlers = build_builtin_handlers(Settings())
        with self.assertRaises(ValueError):
            await handlers["task_import"]({"items": []}, self._ctx())
        with self.assertRaises(ValueError):
            await handlers["task_import"]({"items": [{"to": "/x"}]}, self._ctx())


class ImportCliTests(unittest.TestCase):
    def test_dry_run_and_real_run_and_job(self):
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "links.txt"
            path.write_text(SAMPLE, encoding="utf-8")
            client: Any = MagicMock(spec=PikPakClient)
            client.add_cloud_task.side_effect = [
                {"task_id": "t1"},
                RuntimeError("boom"),
                {"task_id": "t3"},
            ]
            fake_files: Any = MagicMock()
            fake_files.ensure_folder_path.side_effect = lambda p: f"id:{p}"
            settings = Settings(database_url=f"sqlite+aiosqlite:///{Path(tmp, 'c.db').as_posix()}")
            with (
                patch("pikpak_automation.cli.common.get_settings", return_value=settings),
                patch("pikpak_automation.cli.common.build_client", return_value=client),
                patch(
                    "pikpak_automation.services.library_service.FileService",
                    return_value=fake_files,
                ),
            ):
                dry = runner.invoke(
                    app,
                    ["task", "import", str(path), "--root", "/Pornhub", "--dry-run", "--json"],
                )
                self.assertEqual(dry.exit_code, 0, dry.output)
                self.assertEqual(json.loads(dry.output)[0]["to"], "/Pornhub/model-a")

                real = runner.invoke(
                    app, ["task", "import", str(path), "--root", "/Pornhub", "--no-skip-existing"]
                )
                self.assertEqual(real.exit_code, 1, real.output)  # 有失败项
                self.assertIn("新增 2，跳过 0，失败 1", real.output)

                job = runner.invoke(
                    app, ["task", "import", str(path), "--root", "/Pornhub", "--job", "--json"]
                )
                self.assertEqual(job.exit_code, 0, job.output)
                data = json.loads(job.output)
                self.assertEqual(data["kind"], "task_import")
                self.assertEqual(len(data["payload"]["items"]), 3)

                missing = runner.invoke(app, ["task", "import", str(Path(tmp) / "nope.txt")])
                self.assertNotEqual(missing.exit_code, 0)


if __name__ == "__main__":
    unittest.main()
