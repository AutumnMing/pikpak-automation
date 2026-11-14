"""Core 配置测试."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pikpak_automation.core.config import Settings, get_settings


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


if __name__ == "__main__":
    unittest.main()
