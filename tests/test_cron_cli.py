"""pk cron CLI 测试."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from typer.testing import CliRunner

from pikpak_automation.cli.main import app
from pikpak_automation.core.config import Settings

runner = CliRunner()


def _output(result) -> str:
    return result.output + getattr(result, "stderr", "")


class CronCliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "cron.db"
        self.settings = Settings(database_url=f"sqlite+aiosqlite:///{self.db_path.as_posix()}")

    def tearDown(self):
        self.temp.cleanup()

    def invoke(self, args: list[str]):
        with patch(
            "pikpak_automation.cli.common.get_settings",
            return_value=self.settings,
        ):
            return runner.invoke(app, args)

    def test_add_list_remove_upload(self):
        with tempfile.TemporaryDirectory() as tmp:
            local = Path(tmp) / "a.txt"
            local.write_text("hello", encoding="utf-8")
            result = self.invoke(
                [
                    "cron",
                    "add",
                    "daily",
                    "--cron",
                    "0 3 * * *",
                    "--kind",
                    "upload",
                    "--path",
                    str(local),
                    "--remote-name",
                    "remote.txt",
                    "--json",
                ]
            )
            self.assertEqual(result.exit_code, 0, _output(result))
            info = json.loads(result.output)
            self.assertEqual(info["id"], "daily")
            self.assertEqual(info["kind"], "upload")
            self.assertEqual(info["cron"], "0 3 * * *")
            self.assertTrue(info["enabled"])
            self.assertEqual(info["payload"]["path"], str(local))
            self.assertEqual(info["payload"]["name"], "remote.txt")
            self.assertEqual(info["payload"]["parallel"], 3)

        result = self.invoke(["cron", "ls", "--json"])
        self.assertEqual(result.exit_code, 0, _output(result))
        schedules = json.loads(result.output)
        self.assertEqual(len(schedules), 1)
        self.assertEqual(schedules[0]["id"], "daily")

        result = self.invoke(["cron", "rm", "daily", "--json"])
        self.assertEqual(result.exit_code, 0, _output(result))
        self.assertEqual(json.loads(result.output), {"removed": 1, "missing": []})

    def test_add_download(self):
        result = self.invoke(
            [
                "cron",
                "add",
                "nightly",
                "--cron",
                "30 1 * * *",
                "--kind",
                "download",
                "--file-id",
                "f1",
                "--output",
                "out.bin",
                "--json",
            ]
        )

        self.assertEqual(result.exit_code, 0, _output(result))
        info = json.loads(result.output)
        self.assertEqual(info["kind"], "download")
        self.assertEqual(info["payload"]["file_id"], "f1")
        self.assertEqual(info["payload"]["parallel"], 8)

    def test_invalid_cron_rejected(self):
        result = self.invoke(
            [
                "cron",
                "add",
                "bad",
                "--cron",
                "not-a-cron",
                "--kind",
                "upload",
                "--path",
                "a",
            ]
        )

        self.assertEqual(result.exit_code, 1, _output(result))
        self.assertIn("错误", _output(result))

    def test_duplicate_schedule_rejected(self):
        result = self.invoke(
            [
                "cron",
                "add",
                "daily",
                "--cron",
                "0 3 * * *",
                "--kind",
                "upload",
                "--path",
                "a",
                "--json",
            ]
        )
        self.assertEqual(result.exit_code, 0, _output(result))

        result = self.invoke(
            [
                "cron",
                "add",
                "daily",
                "--cron",
                "0 4 * * *",
                "--kind",
                "upload",
                "--path",
                "a",
            ]
        )

        self.assertEqual(result.exit_code, 1, _output(result))
        self.assertIn("已存在", _output(result))

    def test_upload_requires_path(self):
        result = self.invoke(["cron", "add", "bad", "--cron", "0 3 * * *", "--kind", "upload"])

        self.assertEqual(result.exit_code, 1, _output(result))
        self.assertIn("--path", _output(result))

    def test_remove_missing_returns_failure(self):
        result = self.invoke(["cron", "rm", "missing"])

        self.assertEqual(result.exit_code, 1, _output(result))
        self.assertIn("未找到", _output(result))

    def test_enable_disable_and_next_run_at(self):
        add_res = self.invoke(
            [
                "cron",
                "add",
                "nightly",
                "--cron",
                "30 1 * * *",
                "--kind",
                "download",
                "--file-id",
                "f1",
                "--json",
            ]
        )
        self.assertEqual(add_res.exit_code, 0, _output(add_res))

        ls_res = self.invoke(["cron", "ls", "--json"])
        self.assertEqual(ls_res.exit_code, 0, _output(ls_res))
        listed = json.loads(ls_res.output)
        self.assertIsNotNone(listed[0]["next_run_at"])

        dis_res = self.invoke(["cron", "disable", "nightly", "--json"])
        self.assertEqual(dis_res.exit_code, 0, _output(dis_res))
        self.assertFalse(json.loads(dis_res.output)["enabled"])

        ls_disabled = json.loads(self.invoke(["cron", "ls", "--json"]).output)
        self.assertIsNone(ls_disabled[0]["next_run_at"])

        en_res = self.invoke(["cron", "enable", "nightly", "--json"])
        self.assertEqual(en_res.exit_code, 0, _output(en_res))
        self.assertTrue(json.loads(en_res.output)["enabled"])

        missing_res = self.invoke(["cron", "enable", "missing"])
        self.assertEqual(missing_res.exit_code, 1, _output(missing_res))


if __name__ == "__main__":
    unittest.main()
