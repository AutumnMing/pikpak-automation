"""pk catalog CLI 单元测试."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from typer.testing import CliRunner

from pikpak_automation.adapters.pikpak.client import PikPakClient
from pikpak_automation.adapters.pikpak.models import FilePage, PikPakFile
from pikpak_automation.cli.main import app
from pikpak_automation.core.config import Settings

runner = CliRunner()


def _raw(
    item_id: str,
    name: str,
    *,
    kind: str = "drive#file",
    size: str | None = "1024",
    file_hash: str | None = None,
    url: str | None = None,
) -> PikPakFile:
    params = {"url": url} if url else {}
    return PikPakFile.model_validate(
        {
            "id": item_id,
            "name": name,
            "kind": kind,
            "size": size,
            "hash": file_hash,
            "params": params,
        }
    )


class CatalogCliTests(unittest.TestCase):
    def test_sync_search_check_url_dupes_and_stats(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "catalog.db"
            settings = Settings(database_url=f"sqlite+aiosqlite:///{db_path.as_posix()}")

            client = MagicMock(spec=PikPakClient)
            client.list_files.side_effect = [
                FilePage(files=[_raw("d1", "Pornhub", kind="drive#folder", size=None)]),
                FilePage(
                    files=[
                        _raw(
                            "f1",
                            "a.mp4",
                            size="2048",
                            file_hash="h_dup",
                            url="https://example.com/v1",
                        ),
                        _raw(
                            "f2",
                            "b.mp4",
                            size="2048",
                            file_hash="h_dup",
                            url="https://example.com/v1",
                        ),
                    ]
                ),
            ]

            with (
                patch("pikpak_automation.cli.common.get_settings", return_value=settings),
                patch("pikpak_automation.cli.common.build_client", return_value=client),
            ):
                sync_res = runner.invoke(app, ["catalog", "sync", "--json"])
                self.assertEqual(sync_res.exit_code, 0, sync_res.output)
                sync_data = json.loads(sync_res.output)
                self.assertEqual(sync_data["scanned_files"], 2)
                self.assertEqual(sync_data["scanned_folders"], 1)

                search_res = runner.invoke(app, ["catalog", "search", "example.com/v1", "--json"])
                self.assertEqual(search_res.exit_code, 0, search_res.output)
                self.assertEqual(len(json.loads(search_res.output)), 2)

                search_text = runner.invoke(app, ["catalog", "search", "a.mp4"])
                self.assertEqual(search_text.exit_code, 0, search_text.output)
                self.assertIn("/Pornhub/a.mp4", search_text.output)

                check_hit = runner.invoke(
                    app,
                    ["catalog", "check-url", "https://example.com/v1", "--json"],
                )
                self.assertEqual(check_hit.exit_code, 0, check_hit.output)
                self.assertTrue(json.loads(check_hit.output)["exists"])

                check_miss = runner.invoke(
                    app,
                    ["catalog", "check-url", "https://example.com/not-found"],
                )
                self.assertEqual(check_miss.exit_code, 0, check_miss.output)
                self.assertIn("未在本地索引库中找到", check_miss.output)

                dupes_res = runner.invoke(app, ["catalog", "dupes", "--by", "hash", "--json"])
                self.assertEqual(dupes_res.exit_code, 0, dupes_res.output)
                dupes_data = json.loads(dupes_res.output)
                self.assertEqual([item["id"] for item in dupes_data["h_dup"]], ["f1", "f2"])

                stats_res = runner.invoke(app, ["catalog", "stats", "--json"])
                self.assertEqual(stats_res.exit_code, 0, stats_res.output)
                stats_data = json.loads(stats_res.output)
                self.assertEqual(stats_data["files"], 2)
                self.assertEqual(stats_data["total_bytes"], 4096)
                self.assertIsNotNone(stats_data["last_sync"])

                folder_res = runner.invoke(
                    app, ["catalog", "stats", "--by-folder", "--under", "/", "--json"]
                )
                self.assertEqual(folder_res.exit_code, 0, folder_res.output)
                folder_data = json.loads(folder_res.output)["/"]
                self.assertEqual(folder_data[0]["path"], "/Pornhub")
                self.assertEqual(folder_data[0]["files"], 2)
                folder_text = runner.invoke(app, ["catalog", "stats", "--by-folder"])
                self.assertEqual(folder_text.exit_code, 0, folder_text.output)
                self.assertIn("Pornhub", folder_text.output)

                under_res = runner.invoke(
                    app, ["catalog", "search", "mp4", "--under", "/Pornhub", "--json"]
                )
                self.assertEqual(len(json.loads(under_res.output)), 2)
                dupes_under = runner.invoke(
                    app, ["catalog", "dupes", "--under", "/Nowhere", "--json"]
                )
                self.assertEqual(json.loads(dupes_under.output), {})

                show_res = runner.invoke(app, ["catalog", "show", "/Pornhub/a.mp4", "--raw"])
                self.assertEqual(show_res.exit_code, 0, show_res.output)
                show_raw = json.loads(show_res.output)
                self.assertEqual(show_raw["id"], "f1")
                self.assertEqual(show_raw["params"]["url"], "https://example.com/v1")

                job_res = runner.invoke(
                    app,
                    ["jobs", "catalog-sync", "/Pornhub", "--page-size", "100", "--json"],
                )
                self.assertEqual(job_res.exit_code, 0, job_res.output)
                job_data = json.loads(job_res.output)
                self.assertEqual(job_data["kind"], "catalog_sync")
                self.assertEqual(job_data["payload"]["target"], "/Pornhub")

                cron_res = runner.invoke(
                    app,
                    [
                        "cron",
                        "add",
                        "nightly-catalog",
                        "--cron",
                        "0 3 * * *",
                        "--kind",
                        "catalog_sync",
                        "--target",
                        "/Pornhub",
                        "--json",
                    ],
                )
                self.assertEqual(cron_res.exit_code, 0, cron_res.output)
                cron_data = json.loads(cron_res.output)
                self.assertEqual(cron_data["kind"], "catalog_sync")
                self.assertEqual(cron_data["payload"]["target"], "/Pornhub")

                tree_json = runner.invoke(app, ["catalog", "tree", "--json"])
                self.assertEqual(tree_json.exit_code, 0, tree_json.output)
                tree_data = json.loads(tree_json.output)
                self.assertEqual(tree_data[0]["id"], "d1")
                self.assertEqual([c["id"] for c in tree_data[0]["children"]], ["f1", "f2"])

                tree_text = runner.invoke(app, ["catalog", "tree", "/Pornhub"])
                self.assertEqual(tree_text.exit_code, 0, tree_text.output)
                self.assertIn("a.mp4", tree_text.output)
                self.assertIn("[f1]", tree_text.output)

                src_search = runner.invoke(
                    app,
                    ["catalog", "search", "a.mp4", "--source-type", "url", "--json"],
                )
                self.assertEqual(src_search.exit_code, 0, src_search.output)
                self.assertEqual(json.loads(src_search.output)[0]["source_type"], "url")

                size_miss = runner.invoke(
                    app,
                    ["catalog", "search", "a.mp4", "--min-size", "10MB", "--json"],
                )
                self.assertEqual(size_miss.exit_code, 0, size_miss.output)
                self.assertEqual(json.loads(size_miss.output), [])

                csv_out = Path(tmp) / "tree.csv"
                export_res = runner.invoke(
                    app,
                    ["catalog", "tree", "--min-size", "1KB", "-o", str(csv_out)],
                )
                self.assertEqual(export_res.exit_code, 0, export_res.output)
                self.assertTrue(csv_out.exists())
                self.assertIn("a.mp4", csv_out.read_text(encoding="utf-8-sig"))


if __name__ == "__main__":
    unittest.main()
