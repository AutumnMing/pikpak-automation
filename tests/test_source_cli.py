"""pk source CLI 命令单元测试."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from typer.testing import CliRunner

from pikpak_automation.adapters.ytdlp import YtDlpEntry, YtDlpVideoDetail
from pikpak_automation.cli.main import app
from pikpak_automation.core.config import Settings, SiteConfig
from pikpak_automation.services.library_service import AddOutcome
from pikpak_automation.services.source_service import ResolvedSource, SourceFetchResult
from pikpak_automation.storage import Database, SourceRepository


class SourceCliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.runner = CliRunner()
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        self.settings = Settings(
            data_dir=self.tmp_path / "data",
            database_url=f"sqlite+aiosqlite:///{(self.tmp_path / 'test.db').as_posix()}",
            ytdlp_sites={
                "Pornhub": SiteConfig(
                    url_template="https://www.pornhub.com/model/{author}/videos",
                    root="/Pornhub",
                )
            },
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_source_add_ls_enable_disable_rm(self) -> None:
        with patch("pikpak_automation.cli.common.get_settings", return_value=self.settings):
            res_add = self.runner.invoke(
                app,
                ["source", "add", "pornhub", "anastangel", "--profile", "myuyu", "--limit", "20"],
            )
            self.assertEqual(res_add.exit_code, 0, res_add.output)
            self.assertIn("Pornhub/anastangel", res_add.output)

            res_ls = self.runner.invoke(app, ["source", "ls", "--json"])
            self.assertEqual(res_ls.exit_code, 0, res_ls.output)
            rows = json.loads(res_ls.output)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["author"], "anastangel")
            self.assertEqual(rows[0]["profile"], "myuyu")
            self.assertTrue(rows[0]["enabled"])

            res_dis = self.runner.invoke(app, ["source", "disable", "pornhub", "anastangel"])
            self.assertEqual(res_dis.exit_code, 0, res_dis.output)

            res_ls_enabled = self.runner.invoke(app, ["source", "ls", "--json"])
            self.assertEqual(json.loads(res_ls_enabled.output), [])

            res_en = self.runner.invoke(app, ["source", "enable", "pornhub", "anastangel"])
            self.assertEqual(res_en.exit_code, 0, res_en.output)

            res_rm = self.runner.invoke(app, ["source", "rm", "pornhub", "anastangel"])
            self.assertEqual(res_rm.exit_code, 0, res_rm.output)

    def test_source_fetch_dry_run_and_job(self) -> None:
        fake_result = SourceFetchResult(
            source=ResolvedSource(
                site="Pornhub",
                author="anastangel",
                url="https://www.pornhub.com/model/anastangel/videos",
                root="/Pornhub",
                target_folder="/Pornhub/anastangel",
                profile="myuyu",
                limit=10,
                max_submit=10,
                submit_delay=0.0,
            ),
            entries=[YtDlpEntry("pornhub", "v1", "Demo", "https://pornhub.com/v1")],
            outcomes=[],
            dry_run=True,
        )
        fake_service = MagicMock()
        fake_service.fetch_and_submit = AsyncMock(return_value=fake_result)

        with (
            patch("pikpak_automation.cli.common.get_settings", return_value=self.settings),
            patch(
                "pikpak_automation.cli.commands.source.SourceService",
                return_value=fake_service,
            ),
        ):
            res_dry = self.runner.invoke(
                app,
                ["--profile", "myuyu", "source", "fetch", "pornhub", "anastangel", "--dry-run"],
            )
            self.assertEqual(res_dry.exit_code, 0, res_dry.output)
            self.assertIn("dry-run", res_dry.output)
            self.assertIn("https://pornhub.com/v1", res_dry.output)

            res_job = self.runner.invoke(
                app,
                [
                    "--profile",
                    "myuyu",
                    "source",
                    "fetch",
                    "pornhub",
                    "anastangel",
                    "--limit",
                    "10",
                    "--job",
                    "--json",
                ],
            )
            self.assertEqual(res_job.exit_code, 0, res_job.output)
            job_data = json.loads(res_job.output)
            self.assertEqual(job_data["kind"], "source_fetch")
            self.assertEqual(job_data["payload"]["profile"], "myuyu")
            self.assertEqual(job_data["payload"]["limit"], 10)

    def test_source_fetch_failed_outcome_exits_nonzero(self) -> None:
        fake_result = SourceFetchResult(
            source=ResolvedSource(
                site="Pornhub",
                author="anastangel",
                url="https://www.pornhub.com/model/anastangel/videos",
                root="/Pornhub",
                target_folder="/Pornhub/anastangel",
                profile=None,
                limit=None,
                max_submit=10,
                submit_delay=0.0,
            ),
            entries=[YtDlpEntry("pornhub", "v1", "Demo", "https://pornhub.com/v1")],
            outcomes=[AddOutcome(url="https://pornhub.com/v1", status="failed", error="boom")],
            dry_run=False,
        )
        fake_service = MagicMock()
        fake_service.fetch_and_submit = AsyncMock(return_value=fake_result)

        with (
            patch("pikpak_automation.cli.common.get_settings", return_value=self.settings),
            patch(
                "pikpak_automation.cli.commands.source.SourceService",
                return_value=fake_service,
            ),
        ):
            res = self.runner.invoke(
                app, ["source", "fetch", "pornhub", "anastangel", "--no-skip-existing"]
            )
            self.assertEqual(res.exit_code, 1, res.output)
            self.assertIn("失败 1", res.output)

    def test_source_sync_job(self) -> None:
        with patch("pikpak_automation.cli.common.get_settings", return_value=self.settings):
            res = self.runner.invoke(
                app,
                ["source", "sync", "--site", "pornhub", "--job", "--json"],
            )
            self.assertEqual(res.exit_code, 0, res.output)
            job_data = json.loads(res.output)
            self.assertEqual(job_data["kind"], "source_sync")
            self.assertEqual(job_data["payload"]["site"], "pornhub")

    def test_source_stats_and_update(self) -> None:
        import asyncio

        async def _seed() -> None:
            db = Database(self.settings.database_url)
            await db.init()
            try:
                repo = SourceRepository(db.session_factory)
                creator = await repo.upsert(
                    site="Pornhub",
                    creator_uid="anastangel",
                    homepage_url="https://www.pornhub.com/model/anastangel/videos",
                )
                await repo.record_video_snapshot(
                    YtDlpVideoDetail(
                        platform="pornhub",
                        video_id="ph1",
                        title="Demo Video",
                        webpage_url="https://pornhub.com/v1",
                        view_count=2000,
                        like_count=100,
                    ),
                    creator_id=creator.id,
                )
            finally:
                await db.dispose()

        asyncio.run(_seed())
        fake_service = MagicMock()
        fake_service.update_ytdlp = AsyncMock(return_value="yt-dlp is up to date")

        with (
            patch("pikpak_automation.cli.common.get_settings", return_value=self.settings),
            patch(
                "pikpak_automation.cli.commands.source.SourceService",
                return_value=fake_service,
            ),
        ):
            res_stats = self.runner.invoke(app, ["source", "stats", "--json"])
            self.assertEqual(res_stats.exit_code, 0, res_stats.output)
            stats = json.loads(res_stats.output)
            self.assertEqual(len(stats), 1)
            self.assertEqual(stats[0]["view_count"], 2000)

            res_upd = self.runner.invoke(app, ["source", "update"])
            self.assertEqual(res_upd.exit_code, 0, res_upd.output)
            self.assertIn("up to date", res_upd.output)

    def test_source_organize_and_reconcile_cli(self) -> None:
        from pikpak_automation.services.rename_service import (
            OrganizeItem,
            OrganizeResult,
            ReconcileOutcome,
        )

        fake_rename = MagicMock()
        fake_rename.organize_folder = AsyncMock(
            return_value=OrganizeResult(
                folder="/Pornhub/comatozze",
                dry_run=True,
                total_files=1,
                items=[
                    OrganizeItem(
                        file_id="f1",
                        old_name="Old.mp4",
                        status="planned",
                        video_id="ph1",
                        new_name="20260501_000000_ph1.mp4",
                    )
                ],
            )
        )
        fake_rename.reconcile_pending = AsyncMock(
            return_value=[
                ReconcileOutcome(
                    task_id="t1",
                    video_id="ph1",
                    status="done",
                    file_id="f1",
                    old_name="Old.mp4",
                    new_name="20260501_000000_ph1.mp4",
                )
            ]
        )

        with (
            patch("pikpak_automation.cli.common.get_settings", return_value=self.settings),
            patch("pikpak_automation.cli.common.build_client", return_value=MagicMock()),
            patch(
                "pikpak_automation.cli.commands.source.RenameService",
                return_value=fake_rename,
            ),
        ):
            res_org = self.runner.invoke(
                app,
                [
                    "source",
                    "organize",
                    "/Pornhub/comatozze",
                    "--site",
                    "pornhub",
                    "--author",
                    "comatozze",
                    "--dry-run",
                    "--json",
                ],
            )
            self.assertEqual(res_org.exit_code, 0, res_org.output)
            payload = json.loads(res_org.output)
            self.assertEqual(payload["summary"]["planned"], 1)

            res_rec = self.runner.invoke(app, ["source", "reconcile", "--json"])
            self.assertEqual(res_rec.exit_code, 0, res_rec.output)
            rec_payload = json.loads(res_rec.output)
            self.assertEqual(rec_payload[0]["status"], "done")


if __name__ == "__main__":
    unittest.main()
