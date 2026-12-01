"""清理候选报告(CatalogService.cleanup_report / pk catalog cleanup)测试."""

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from typer.testing import CliRunner

from pikpak_automation.adapters.pikpak.client import PikPakClient
from pikpak_automation.adapters.pikpak.models import FilePage, PikPakFile
from pikpak_automation.cli.main import app
from pikpak_automation.core.config import Settings
from pikpak_automation.services import CatalogService
from pikpak_automation.storage import CatalogRepository, Database


def _item(
    item_id: str,
    name: str,
    *,
    parent_id: str = "",
    folder: bool = False,
    size: str = "100",
    file_hash: str | None = None,
    height: str | None = None,
    duration: str | None = None,
    created: str = "2026-01-01T00:00:00Z",
) -> PikPakFile:
    params: dict[str, str] = {}
    if height:
        params["height"] = height
    if duration:
        params["duration"] = duration
    return PikPakFile.model_validate(
        {
            "id": item_id,
            "name": name,
            "kind": "drive#folder" if folder else "drive#file",
            "parent_id": parent_id,
            "size": None if folder else size,
            "hash": file_hash,
            "created_time": created,
            "params": params,
        }
    )


def _client() -> Any:
    client = MagicMock(spec=PikPakClient)
    client.list_files.side_effect = [
        FilePage(files=[_item("d1", "Pornhub", folder=True)]),
        FilePage(
            files=[
                _item("m1", "model-a", parent_id="d1", folder=True),
                _item("m2", "model-empty", parent_id="d1", folder=True),
            ]
        ),
        FilePage(
            files=[
                _item("a", "a.mp4", parent_id="m1", height="480", duration="30", file_hash="H"),
                _item(
                    "b",
                    "b.mp4",
                    parent_id="m1",
                    height="1080",
                    duration="600",
                    file_hash="H",
                    created="2026-02-01T00:00:00Z",
                ),
                _item("c", "c.mp4", parent_id="m1", height="1080", duration="900"),
                _item("n", "nometa.mp4", parent_id="m1"),
            ]
        ),
        FilePage(files=[]),
    ]
    return client


class CleanupServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.database = Database("sqlite+aiosqlite:///:memory:")
        await self.database.init()
        self.repo = CatalogRepository(self.database.session_factory)
        self.service = CatalogService(self.repo, _client())
        await self.service.sync()

    async def asyncTearDown(self):
        await self.database.dispose()

    async def test_requires_a_criterion(self):
        with self.assertRaises(ValueError):
            await self.service.cleanup_report()

    async def test_low_res_short_and_missing_metadata_not_hit(self):
        report = await self.service.cleanup_report(min_height=720, min_duration=60)
        self.assertEqual([i.id for i in report.low_res], ["a"])
        self.assertEqual([i.id for i in report.short], ["a"])
        self.assertEqual([i.id for i in report.removable_records()], ["a"])  # 去重

    async def test_empty_folders_and_under(self):
        report = await self.service.cleanup_report(empty_folders=True)
        self.assertEqual([i.id for i in report.empty_folders], ["m2"])
        scoped = await self.service.cleanup_report(empty_folders=True, under="/Pornhub/model-a")
        self.assertEqual(scoped.empty_folders, [])

    async def test_dupes_keep_earliest(self):
        report = await self.service.cleanup_report(dupes=True)
        self.assertEqual(len(report.duplicates), 1)
        keep, extras = report.duplicates[0]
        self.assertEqual(keep.id, "a")
        self.assertEqual([i.id for i in extras], ["b"])
        self.assertEqual([i.id for i in report.removable_records()], ["b"])


class CleanupCliTests(unittest.TestCase):
    def test_report_apply_and_confirm(self):
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings(database_url=f"sqlite+aiosqlite:///{Path(tmp, 'c.db').as_posix()}")
            client = _client()
            fake_files: Any = MagicMock()
            with (
                patch("pikpak_automation.cli.common.get_settings", return_value=settings),
                patch("pikpak_automation.cli.common.build_client", return_value=client),
                patch(
                    "pikpak_automation.services.file_service.FileService", return_value=fake_files
                ),
            ):
                self.assertEqual(runner.invoke(app, ["catalog", "sync"]).exit_code, 0)

                none = runner.invoke(app, ["catalog", "cleanup"])
                self.assertNotEqual(none.exit_code, 0)

                rep = runner.invoke(
                    app, ["catalog", "cleanup", "--min-height", "720", "--empty-folders", "--json"]
                )
                self.assertEqual(rep.exit_code, 0, rep.output)
                data = json.loads(rep.output)
                self.assertEqual([i["id"] for i in data["low_res"]], ["a"])
                self.assertEqual([i["id"] for i in data["empty_folders"]], ["m2"])
                self.assertEqual(data["removable_count"], 2)

                text = runner.invoke(app, ["catalog", "cleanup", "--min-height", "720"])
                self.assertIn("仅报告", text.output)
                fake_files.delete.assert_not_called()

                declined = runner.invoke(
                    app, ["catalog", "cleanup", "--min-height", "720", "--apply"], input="n\n"
                )
                self.assertIn("已取消", declined.output)
                fake_files.delete.assert_not_called()

                done = runner.invoke(
                    app, ["catalog", "cleanup", "--min-height", "720", "--apply", "--yes"]
                )
                self.assertEqual(done.exit_code, 0, done.output)
                fake_files.delete.assert_called_once_with(["a"])


if __name__ == "__main__":
    unittest.main()
