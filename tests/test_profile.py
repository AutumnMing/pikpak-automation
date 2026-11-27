"""多账号 profile 单元测试."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from typer.testing import CliRunner

from pikpak_automation.api import create_app
from pikpak_automation.cli import common
from pikpak_automation.cli.main import app
from pikpak_automation.core.config import Settings, validate_profile_name
from pikpak_automation.tasks.handlers import build_transfer_service

runner = CliRunner()


class ProfileConfigTests(unittest.TestCase):
    def test_default_profile_disabled(self):
        settings = Settings()

        self.assertIsNone(settings.resolve_profile_name())
        self.assertIsNone(settings.resolve_profile_dir())
        self.assertEqual(settings.effective_profiles_dir, Path("data/profiles"))

    def test_resolve_explicit_and_default_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings(data_dir=Path(tmp), default_profile="work")
            self.assertEqual(settings.resolve_profile_name(), "work")
            self.assertEqual(settings.resolve_profile_dir(), Path(tmp) / "profiles" / "work")
            self.assertEqual(
                settings.resolve_profile_dir("personal"),
                Path(tmp) / "profiles" / "personal",
            )

    def test_invalid_profile_name_rejected(self):
        for bad in ("", "../escape", "a/b", "a b", ".hidden", "-bad"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_profile_name(bad)


class ProfileCliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db_path = self.root / "jobs.db"
        self.settings = Settings(
            data_dir=self.root,
            database_url=f"sqlite+aiosqlite:///{self.db_path.as_posix()}",
        )

    def tearDown(self):
        common.set_active_profile(None)
        self.temp.cleanup()

    def test_build_executor_injects_pikpak_dir(self):
        default_exec = common.build_executor(self.settings)
        self.assertNotIn("PIKPAK_DIR", default_exec._env_overrides)

        work_exec = common.build_executor(self.settings, profile="work")
        expected = self.root / "profiles" / "work"
        self.assertEqual(work_exec._env_overrides["PIKPAK_DIR"], str(expected))
        self.assertTrue(expected.is_dir())

    def test_invalid_global_profile_exits_nonzero(self):
        result = runner.invoke(app, ["--profile", "../bad", "status"])
        self.assertEqual(result.exit_code, 1)

    def test_profile_ls_and_rm(self):
        work_dir = self.root / "profiles" / "work"
        work_dir.mkdir(parents=True)
        (work_dir / ".credentials.json").write_text("{}", encoding="utf-8")
        personal_dir = self.root / "profiles" / "personal"
        personal_dir.mkdir(parents=True)

        with patch("pikpak_automation.cli.common.get_settings", return_value=self.settings):
            ls_res = runner.invoke(app, ["profile", "ls", "--json"])
            self.assertEqual(ls_res.exit_code, 0, ls_res.output)
            items = json.loads(ls_res.output)
            self.assertEqual([item["name"] for item in items], ["personal", "work"])
            self.assertFalse(items[0]["has_credentials"])
            self.assertTrue(items[1]["has_credentials"])

            rm_res = runner.invoke(app, ["profile", "rm", "personal", "--json"])
            self.assertEqual(rm_res.exit_code, 0, rm_res.output)
            self.assertFalse(personal_dir.exists())

    def test_jobs_and_cron_propagate_profile_to_payload(self):
        sample = self.root / "a.txt"
        sample.write_text("hello", encoding="utf-8")

        with patch("pikpak_automation.cli.common.get_settings", return_value=self.settings):
            job_res = runner.invoke(
                app,
                ["--profile", "work", "jobs", "upload", str(sample), "--json"],
            )
            self.assertEqual(job_res.exit_code, 0, job_res.output)
            self.assertEqual(json.loads(job_res.output)["payload"]["profile"], "work")

            cron_res = runner.invoke(
                app,
                [
                    "--profile",
                    "work",
                    "cron",
                    "add",
                    "daily",
                    "--cron",
                    "0 3 * * *",
                    "--kind",
                    "upload",
                    "--path",
                    str(sample),
                    "--json",
                ],
            )
            self.assertEqual(cron_res.exit_code, 0, cron_res.output)
            self.assertEqual(json.loads(cron_res.output)["payload"]["profile"], "work")


class ProfileHandlerAndApiTests(unittest.TestCase):
    def test_build_transfer_service_with_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings(data_dir=Path(tmp))
            service = build_transfer_service(settings, profile="acc2")
            expected = Path(tmp) / "profiles" / "acc2"
            self.assertEqual(service._client.executor._env_overrides["PIKPAK_DIR"], str(expected))
            self.assertTrue(expected.is_dir())

    def test_api_accepts_valid_profile_and_rejects_invalid(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "api.db"
            settings = Settings(
                data_dir=Path(tmp),
                database_url=f"sqlite+aiosqlite:///{db_path.as_posix()}",
                api_key="test-key",
            )
            headers = {"X-API-Key": "test-key"}
            with TestClient(create_app(settings)) as client:
                ok_resp = client.post(
                    "/api/v1/jobs",
                    headers=headers,
                    json={
                        "kind": "download",
                        "payload": {"file_id": "f1", "profile": "acc1"},
                    },
                )
                self.assertEqual(ok_resp.status_code, 202, ok_resp.text)
                self.assertEqual(ok_resp.json()["payload"]["profile"], "acc1")

                bad_resp = client.post(
                    "/api/v1/jobs",
                    headers=headers,
                    json={
                        "kind": "download",
                        "payload": {"file_id": "f1", "profile": "../bad"},
                    },
                )
                self.assertEqual(bad_resp.status_code, 422, bad_resp.text)
