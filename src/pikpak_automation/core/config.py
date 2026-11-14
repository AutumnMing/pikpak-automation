"""应用配置加载."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    YamlConfigSettingsSource,
)

CONFIG_ENV = "PIKPAK_AUTOMATION_CONFIG"
DEFAULT_CONFIG_PATH = Path("config/settings.yaml")


class Settings(BaseSettings):
    """应用配置, 支持 YAML 文件与环境变量覆盖."""

    model_config = SettingsConfigDict(
        env_prefix="PIKPAK_AUTOMATION_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "pikpak-automation"
    data_dir: Path = Path("data")
    log_dir: Path | None = None
    log_level: str = "INFO"
    database_url: str = "sqlite+aiosqlite:///data/pikpak.db"
    pikpak_cli_path: str | None = None
    pikpak_timeout: float | None = 60.0
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    api_key: str | None = None
    worker_concurrency: int = 2

    @property
    def effective_log_dir(self) -> Path:
        """日志目录, 未显式配置时放在数据目录下."""
        return self.log_dir or self.data_dir / "logs"

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        sources: list[PydanticBaseSettingsSource] = [
            init_settings,
            env_settings,
            dotenv_settings,
        ]
        config_path = Path(os.environ.get(CONFIG_ENV, DEFAULT_CONFIG_PATH)).expanduser()
        if config_path.is_file():
            sources.append(YamlConfigSettingsSource(settings_cls, yaml_file=config_path))
        sources.append(file_secret_settings)
        return tuple(sources)


@lru_cache
def get_settings() -> Settings:
    """返回进程内共享的配置实例."""
    return Settings()
