"""Core 配置测试."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pikpak_automation.core.config import Settings, SiteConfig, get_settings


class SettingsTests(unittest.TestCase):
    def test_defaults(self):
        settings = Settings()

        self.assertEqual(settings.app_name, "pikpak-automation")
        self.assertEqual(settings.data_dir, Path("data"))
        self.assertEqual(settings.pikpak_timeout, 60.0)
        self.assertEqual(settings.effective_log_dir, Path("data/logs"))

    def test_env_override(self):
        with patch.dict(
            os.environ,
            {
                "PIKPAK_AUTOMATION_LOG_LEVEL": "DEBUG",
                "PIKPAK_AUTOMATION_API_PORT": "9000",
                "PIKPAK_AUTOMATION_API_KEY": "env-secret",
            },
        ):
            settings = Settings()

        self.assertEqual(settings.log_level, "DEBUG")
        self.assertEqual(settings.api_port, 9000)
        self.assertEqual(settings.api_key, "env-secret")

    def test_yaml_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.yaml"
            path.write_text("log_level: WARNING\napi_port: 9100\n", encoding="utf-8")
            with patch.dict(os.environ, {"PIKPAK_AUTOMATION_CONFIG": str(path)}):
                settings = Settings()

        self.assertEqual(settings.log_level, "WARNING")
        self.assertEqual(settings.api_port, 9100)

    def test_get_settings_is_cached(self):
        get_settings.cache_clear()
        try:
            self.assertIs(get_settings(), get_settings())
        finally:
            get_settings.cache_clear()

    def test_ytdlp_sites_yaml_and_lookup(self):
        yaml_content = """
ytdlp_path: D:/tools/yt-dlp.exe
ytdlp_timeout: 90
ytdlp_export_dir: D:/exports/ytdlp
ytdlp_sites:
  Pornhub:
    url_template: "https://www.pornhub.com/model/{author}/videos"
    root: "/Pornhub"
    ytdlp_args: ["--sleep-requests", "2"]
    profile: "myuyu"
    default_limit: 20
    submit_delay: 1.5
"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.yaml"
            path.write_text(yaml_content, encoding="utf-8")
            with patch.dict(os.environ, {"PIKPAK_AUTOMATION_CONFIG": str(path)}):
                settings = Settings()

        self.assertEqual(settings.ytdlp_path, "D:/tools/yt-dlp.exe")
        self.assertEqual(settings.ytdlp_timeout, 90.0)
        self.assertEqual(settings.ytdlp_export_dir, Path("D:/exports/ytdlp"))
        matched = settings.get_site_config("pornhub")
        self.assertIsNotNone(matched)
        assert matched is not None
        key, cfg = matched
        self.assertEqual(key, "Pornhub")
        self.assertEqual(
            cfg.build_url("anastangel"),
            "https://www.pornhub.com/model/anastangel/videos",
        )
        self.assertEqual(cfg.root, "/Pornhub")
        self.assertEqual(cfg.ytdlp_args, ["--sleep-requests", "2"])
        self.assertEqual(cfg.profile, "myuyu")
        self.assertEqual(cfg.default_limit, 20)
        self.assertEqual(cfg.submit_delay, 1.5)

    def test_site_config_validation(self):
        with self.assertRaises(ValueError):
            SiteConfig(url_template="https://example.com/{author}", profile="../bad")
        with self.assertRaises(ValueError):
            SiteConfig(url_template="https://example.com/{author}", default_limit=0)
        with self.assertRaises(ValueError):
            SiteConfig(url_template="https://example.com/{author}", submit_delay=-0.1)


if __name__ == "__main__":
    unittest.main()
