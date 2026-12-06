"""LibraryService(按作者目录入库) 单元测试."""

import json
import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from typer.testing import CliRunner

from pikpak_automation.adapters.pikpak.client import PikPakClient
from pikpak_automation.cli.main import app
from pikpak_automation.services.library_service import LibraryService, join_target


def _service(repo: Any = None) -> tuple[LibraryService, Any]:
    client: Any = MagicMock(spec=PikPakClient)
    client.add_cloud_task.side_effect = lambda url, parent_id="": {
        "task_id": f"t-{url[-1]}",
        "file_name": "f",
    }
    service = LibraryService(client, repo)
    files: Any = MagicMock()
    files.ensure_folder_path.side_effect = lambda path: f"id:{path}"
    service._files = files
    return service, client


class LibraryServiceTests(unittest.IsolatedAsyncioTestCase):
    def test_join_target(self):
        self.assertEqual(join_target("/YouTube/", "/某UP主"), "/YouTube/某UP主")
        self.assertEqual(join_target("/Pornhub", None), "/Pornhub")
        self.assertEqual(join_target(None, "x"), "/x")
        self.assertIsNone(join_target("", ""))

    async def test_add_creates_folder_and_submits(self):
        service, client = _service()

        outcome = await service.add("https://youtu.be/1", to="/YouTube/up")

        self.assertEqual(outcome.status, "added")
        self.assertEqual(outcome.folder_id, "id:/YouTube/up")
        self.assertEqual(outcome.task_id, "t-1")
        client.add_cloud_task.assert_called_once_with(
            "https://youtu.be/1", parent_id="id:/YouTube/up"
        )

    async def test_add_without_to_uses_root(self):
        service, client = _service()
        await service.add("https://youtu.be/2")
        client.add_cloud_task.assert_called_once_with("https://youtu.be/2", parent_id="")

    async def test_skip_existing_uses_catalog(self):
        repo = MagicMock()
        repo.find_by_source_url = AsyncMock(return_value=[SimpleNamespace(path="/Pornhub/a/x.mp4")])
        service, client = _service(repo)

        outcome = await service.add("https://x/1", to="/Pornhub/a", skip_existing=True)

        self.assertEqual(outcome.status, "skipped")
        self.assertEqual(outcome.existing, ["/Pornhub/a/x.mp4"])
        client.add_cloud_task.assert_not_called()

    async def test_skip_existing_requires_repo(self):
        service, _ = _service()
        with self.assertRaises(ValueError):
            await service.add("https://x/1", skip_existing=True)

    async def test_add_many_isolates_failures_dedupes_and_caches_folders(self):
        repo = MagicMock()
        repo.find_by_source_url = AsyncMock(return_value=[])
        service, client = _service(repo)
        client.add_cloud_task.side_effect = [
            {"task_id": "t1"},
            RuntimeError("boom"),
            {"task_id": "t3"},
        ]

        outcomes = await service.add_many(
            [
                ("https://a/1", "/P/m1"),
                ("https://a/2", "/P/m1"),
                ("https://a/1", "/P/m1"),  # 本批次重复
                ("https://a/3", "/P/m2"),
            ]
        )

        self.assertEqual([o.status for o in outcomes], ["added", "failed", "skipped", "added"])
        self.assertEqual(outcomes[1].error, "boom")
        # 同一目录只解析一次
        ensure_mock: Any = service._files.ensure_folder_path
        paths = [c.args[0] for c in ensure_mock.call_args_list]
        self.assertEqual(paths, ["/P/m1", "/P/m2"])


class TaskAddCliTests(unittest.TestCase):
    def test_task_add_to_and_json(self):
        runner = CliRunner()
        client: Any = MagicMock(spec=PikPakClient)
        client.add_cloud_task.return_value = {"task_id": "t9", "file_name": "n"}
        with (
            patch("pikpak_automation.cli.common.build_client", return_value=client),
            patch(
                "pikpak_automation.cli.commands.task.LibraryService.add",
                new=AsyncMock(
                    return_value=SimpleNamespace(
                        status="added",
                        existing=[],
                        folder="/YouTube/up",
                        task_id="t9",
                        file_name="n",
                        to_dict=lambda: {"status": "added", "task_id": "t9"},
                    )
                ),
            ) as add,
        ):
            res = runner.invoke(app, ["task", "add", "https://youtu.be/1", "--to", "/YouTube/up"])
            self.assertEqual(res.exit_code, 0, res.output)
            self.assertIn("/YouTube/up", res.output)
            self.assertIn("t9", res.output)
            add.assert_awaited_once()

            js = runner.invoke(
                app, ["task", "add", "https://youtu.be/1", "--to", "/YouTube/up", "--json"]
            )
            self.assertEqual(json.loads(js.output)["task_id"], "t9")

            bad = runner.invoke(app, ["task", "add", "u", "--to", "/a", "-p", "id"])
            self.assertNotEqual(bad.exit_code, 0)


if __name__ == "__main__":
    unittest.main()
