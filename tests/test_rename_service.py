"""RenameService、RenameRepository 与 ID 去重单元测试."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

from pikpak_automation.adapters.pikpak.models import PikPakFile, PikPakTask
from pikpak_automation.adapters.ytdlp import YtDlpEntry, YtDlpVideoDetail
from pikpak_automation.services.library_service import LibraryService
from pikpak_automation.services.rename_service import RenameService
from pikpak_automation.storage import (
    CatalogEntry,
    CatalogRepository,
    Database,
    RenameRepository,
    SourceRepository,
)


class RenameServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.db = Database(f"sqlite+aiosqlite:///{self.db_path.as_posix()}")
        await self.db.init()
        self.rename_repo = RenameRepository(self.db.session_factory)
        self.catalog_repo = CatalogRepository(self.db.session_factory)
        self.source_repo = SourceRepository(self.db.session_factory)

    async def asyncTearDown(self) -> None:
        await self.db.dispose()
        self.tmp.cleanup()

    async def test_reconcile_pending_renames_completed_task_and_updates_catalog(self) -> None:
        await self.catalog_repo.upsert_files(
            [
                CatalogEntry(
                    profile="default",
                    id="file-1",
                    parent_id="dir-1",
                    path="/Pornhub/comatozze/Old Title.mp4",
                    name="Old Title.mp4",
                    kind="file",
                    source_url="https://www.pornhub.com/view_video.php?viewkey=ph123",
                )
            ]
        )
        await self.rename_repo.enqueue(
            task_id="task-1",
            profile="default",
            platform="pornhub",
            video_id="ph123",
            target_stem="20260501_000000_ph123",
            folder_id="dir-1",
            source_url="https://www.pornhub.com/view_video.php?viewkey=ph123",
        )

        client = MagicMock()
        client.get_task.return_value = PikPakTask(
            id="task-1",
            status="Complete",
            file_id="file-1",
            file_name="Old Title.mp4",
        )
        client.list_files.return_value = MagicMock(files=[], next_page_token=None)
        client.rename.return_value = {"id": "file-1"}

        svc = RenameService(
            client,
            rename_repo=self.rename_repo,
            catalog_repo=self.catalog_repo,
            profile="default",
        )
        outcomes = await svc.reconcile_pending()

        self.assertEqual(len(outcomes), 1)
        self.assertEqual(outcomes[0].status, "done")
        self.assertEqual(outcomes[0].new_name, "20260501_000000_ph123.mp4")
        client.rename.assert_called_once_with("file-1", "20260501_000000_ph123.mp4")

        row = await self.rename_repo.get("task-1")
        assert row is not None
        self.assertEqual(row.status, "done")

        rec = await self.catalog_repo.get_file("file-1", profile="default")
        assert rec is not None
        self.assertEqual(rec.name, "20260501_000000_ph123.mp4")
        self.assertEqual(rec.path, "/Pornhub/comatozze/20260501_000000_ph123.mp4")

    async def test_reconcile_pending_skips_when_video_id_conflict_exists(self) -> None:
        await self.catalog_repo.upsert_files(
            [
                CatalogEntry(
                    profile="default",
                    id="file-existing",
                    parent_id="dir-1",
                    path="/Pornhub/comatozze/20260501_000000_ph123.mp4",
                    name="20260501_000000_ph123.mp4",
                    kind="file",
                )
            ]
        )
        await self.rename_repo.enqueue(
            task_id="task-dup",
            profile="default",
            platform="pornhub",
            video_id="ph123",
            target_stem="20260501_000000_ph123",
            folder_id="dir-1",
        )

        client = MagicMock()
        client.get_task.return_value = PikPakTask(
            id="task-dup",
            status="Complete",
            file_id="file-new",
            file_name="Duplicate.mp4",
        )

        svc = RenameService(
            client,
            rename_repo=self.rename_repo,
            catalog_repo=self.catalog_repo,
            profile="default",
        )
        outcomes = await svc.reconcile_pending()

        self.assertEqual(len(outcomes), 1)
        self.assertEqual(outcomes[0].status, "conflict")
        client.rename.assert_not_called()

    async def test_library_dedup_by_video_id(self) -> None:
        await self.catalog_repo.upsert_files(
            [
                CatalogEntry(
                    profile="default",
                    id="file-1",
                    parent_id="dir-1",
                    path="/Pornhub/comatozze/20260501_000000_ph999.mp4",
                    name="20260501_000000_ph999.mp4",
                    kind="file",
                )
            ]
        )
        client = MagicMock()
        library = LibraryService(client, self.catalog_repo, profile="default")
        outcome = await library.add(
            "https://www.pornhub.com/view_video.php?viewkey=ph999&utm_source=1",
            to="/Pornhub/comatozze",
            skip_existing=True,
            video_id="ph999",
        )
        self.assertEqual(outcome.status, "skipped")
        self.assertEqual(outcome.existing, ["/Pornhub/comatozze/20260501_000000_ph999.mp4"])
        client.add_cloud_task.assert_not_called()

    async def test_organize_folder_source_url_title_fallback_and_conflicts(self) -> None:
        folder = PikPakFile(id="dir-1", name="comatozze", kind="folder")
        f_std = PikPakFile(id="f0", name="20260101_000000_ph0.mp4", kind="file")
        f_url = PikPakFile.model_validate(
            {
                "id": "f1",
                "name": "Video One.mp4",
                "kind": "file",
                "params": {"url": "https://www.pornhub.com/view_video.php?viewkey=ph1"},
            }
        )
        f_title = PikPakFile(id="f2", name="Video Two!.mp4", kind="file")
        f_dup_a = PikPakFile.model_validate(
            {
                "id": "f3",
                "name": "Dup A.mp4",
                "kind": "file",
                "params": {"url": "https://www.pornhub.com/view_video.php?viewkey=ph3"},
            }
        )
        f_dup_b = PikPakFile.model_validate(
            {
                "id": "f4",
                "name": "Dup B.mp4",
                "kind": "file",
                "params": {"url": "https://www.pornhub.com/view_video.php?viewkey=ph3"},
            }
        )

        client = MagicMock()
        client.list_files.side_effect = [
            MagicMock(files=[folder], next_page_token=None),  # resolve /Pornhub
            MagicMock(
                files=[folder], next_page_token=None
            ),  # resolve /Pornhub/comatozze (fallback)
            MagicMock(
                files=[f_std, f_url, f_title, f_dup_a, f_dup_b],
                next_page_token=None,
            ),
        ]
        # Make resolve_path simple by patching FileService.resolve_path on instance or mocking list_files
        client.get_file.side_effect = lambda fid: {
            "f2": f_title,
        }[fid]

        ytdlp = MagicMock()
        ytdlp.afetch_playlist = AsyncMock(
            return_value=[
                YtDlpEntry(
                    platform="pornhub",
                    video_id="ph2",
                    title="Video Two",
                    webpage_url="https://www.pornhub.com/view_video.php?viewkey=ph2",
                )
            ]
        )

        async def _detail(url: str, *, extra_args=()):
            if "ph1" in url:
                return YtDlpVideoDetail(
                    platform="pornhub",
                    video_id="ph1",
                    title="Video One",
                    webpage_url=url,
                    upload_date="20260201",
                )
            if "ph2" in url:
                return YtDlpVideoDetail(
                    platform="pornhub",
                    video_id="ph2",
                    title="Video Two",
                    webpage_url=url,
                    upload_date="20260202",
                )
            if "ph3" in url:
                return YtDlpVideoDetail(
                    platform="pornhub",
                    video_id="ph3",
                    title="Dup",
                    webpage_url=url,
                    upload_date="20260203",
                )
            return None

        ytdlp.afetch_video_detail = AsyncMock(side_effect=_detail)

        svc = RenameService(
            client,
            rename_repo=self.rename_repo,
            catalog_repo=self.catalog_repo,
            source_repo=self.source_repo,
            ytdlp_client=ytdlp,
            profile="default",
        )
        svc._files.resolve_path = MagicMock(return_value="dir-1")  # type: ignore[method-assign]
        client.list_files.side_effect = [
            MagicMock(
                files=[f_std, f_url, f_title, f_dup_a, f_dup_b],
                next_page_token=None,
            )
        ]

        res = await svc.organize_folder(
            "/Pornhub/comatozze",
            creator_url="https://www.pornhub.com/model/comatozze/videos",
            dry_run=False,
        )

        by_id = {item.file_id: item for item in res.items}
        self.assertEqual(by_id["f0"].status, "skipped_standard")
        self.assertEqual(by_id["f1"].status, "renamed")
        self.assertEqual(by_id["f1"].new_name, "20260201_000000_ph1.mp4")
        self.assertEqual(by_id["f2"].status, "renamed")
        self.assertEqual(by_id["f2"].new_name, "20260202_000000_ph2.mp4")
        self.assertEqual(by_id["f3"].status, "conflict")
        self.assertEqual(by_id["f4"].status, "conflict")
        self.assertIn("ph3", res.conflicts)
        self.assertEqual(client.rename.call_count, 2)


if __name__ == "__main__":
    unittest.main()
