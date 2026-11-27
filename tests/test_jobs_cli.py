"""pk jobs 与 worker CLI 测试."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from typer.testing import CliRunner

from pikpak_automation.cli.main import app
from pikpak_automation.core.config import Settings

runner = CliRunner()


class JobsCliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "jobs.db"
        self.settings = Settings(database_url=f"sqlite+aiosqlite:///{self.db_path.as_posix()}")

    def tearDown(self):
        self.temp.cleanup()

    def invoke(self, args: list[str]):
        with patch(
            "pikpak_automation.cli.common.get_settings",
            return_value=self.settings,
        ):
            return runner.invoke(app, args)

    def test_api_requires_api_key(self):
        result = self.invoke(["api"])

        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIn("未配置 api_key", result.output)

    def test_worker_once_without_jobs(self):
        result = self.invoke(["worker", "--once"])

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("已处理任务：0 个", result.output)

    def test_submit_list_get_cancel(self):
        with tempfile.TemporaryDirectory() as tmp:
            local = Path(tmp) / "a.txt"
            local.write_text("hello", encoding="utf-8")
            result = self.invoke(["jobs", "upload", str(local), "-p", "p1", "--json"])
            self.assertEqual(result.exit_code, 0, result.output)
            payload = json.loads(result.output)
            job_id = payload["id"]
            self.assertEqual(payload["kind"], "upload")
            self.assertEqual(payload["status"], "pending")
            self.assertEqual(payload["payload"]["path"], str(local))
            self.assertEqual(payload["payload"]["parent_id"], "p1")

        result = self.invoke(["jobs", "get", job_id, "--json"])
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(json.loads(result.output)["status"], "pending")

        result = self.invoke(["jobs", "ls", "--json"])
        self.assertEqual(result.exit_code, 0, result.output)
        jobs = json.loads(result.output)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["id"], job_id)

        result = self.invoke(["jobs", "cancel", job_id])
        self.assertEqual(result.exit_code, 0, result.output)

        result = self.invoke(["jobs", "get", job_id, "--json"])
        self.assertEqual(json.loads(result.output)["status"], "cancelled")

    def test_submit_download_and_watch_cancelled(self):
        result = self.invoke(["jobs", "download", "f1", "-o", "out.bin", "--json"])
        self.assertEqual(result.exit_code, 0, result.output)
        payload = json.loads(result.output)
        job_id = payload["id"]
        self.assertEqual(payload["kind"], "download")
        self.assertEqual(payload["payload"]["file_id"], "f1")

        result = self.invoke(["jobs", "cancel", job_id])
        self.assertEqual(result.exit_code, 0, result.output)

        result = self.invoke(["jobs", "watch", job_id, "--interval", "0.2"])
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn("cancelled", result.output)


if __name__ == "__main__":
    unittest.main()
