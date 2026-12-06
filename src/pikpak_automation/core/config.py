"""应用配置加载."""

from __future__ import annotations

import os
import re
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel, Field, field_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    YamlConfigSettingsSource,
)

CONFIG_ENV = "PIKPAK_AUTOMATION_CONFIG"
DEFAULT_CONFIG_PATH = Path("config/settings.yaml")
_PROFILE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def validate_profile_name(profile: str) -> str:
    """校验账号 profile 名称, 防止路径穿越."""
    if not _PROFILE_NAME_RE.match(profile):
        raise ValueError(f"非法的 profile 名称: {profile!r}，只允许字母、数字、下划线和连字符")
    return profile


class SiteConfig(BaseModel):
    """yt-dlp 站点模板配置."""

    url_template: str
    root: str = ""
    ytdlp_args: list[str] = Field(default_factory=list)
    profile: str | None = None
    default_limit: int | None = None
    max_submit: int | None = None
    submit_delay: float = 0.0
    rename_by_id: bool | None = None

    @field_validator("profile")
    @classmethod
    def _validate_profile(cls, value: str | None) -> str | None:
        if value is None or value == "":
            return None
        return validate_profile_name(value)

    @field_validator("default_limit", "max_submit")
    @classmethod
    def _validate_positive_limit(cls, value: int | None) -> int | None:
        if value is not None and value < 1:
            raise ValueError(f"抓取或提交上限必须大于等于 1，当前为 {value}")
        return value

    @field_validator("submit_delay")
    @classmethod
    def _validate_submit_delay(cls, value: float) -> float:
        if value < 0:
            raise ValueError(f"submit_delay 不能为负数，当前为 {value}")
        return value

    def build_url(self, author: str) -> str:
        """根据作者标识拼接目标主页 URL."""
        return self.url_template.format(author=author)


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
    profiles_dir: Path | None = None
    default_profile: str | None = None
    log_level: str = "INFO"
    database_url: str = "sqlite+aiosqlite:///data/pikpak.db"
    pikpak_cli_path: str | None = None
    pikpak_timeout: float | None = 60.0
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    api_key: str | None = None
    worker_concurrency: int = 2
    library_roots: list[str] = []
    sevenzip_path: str | None = None
    compress_format: str = "7z"
    compress_level: int = 5
    compress_volume_size: str | None = None
    compress_password: str | None = None
    compress_delete_source: bool = False
    ytdlp_path: str | None = None
    ytdlp_timeout: float | None = 120.0
    ytdlp_export_dir: Path | None = None
    ytdlp_max_submit: int | None = 10
    ytdlp_track_metadata: bool = False
    ytdlp_auto_update: bool = False
    ytdlp_rename_by_id: bool = True
    ytdlp_sites: dict[str, SiteConfig] = Field(default_factory=dict)

    @field_validator("compress_format")
    @classmethod
    def _validate_compress_format(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in {"7z", "zip"}:
            raise ValueError(f"不支持的压缩格式: {value!r}，仅支持 7z 或 zip")
        return normalized

    @field_validator("compress_level")
    @classmethod
    def _validate_compress_level(cls, value: int) -> int:
        if not 0 <= value <= 9:
            raise ValueError(f"压缩级别必须在 0-9 之间，当前为 {value}")
        return value

    @field_validator("default_profile")
    @classmethod
    def _validate_default_profile(cls, value: str | None) -> str | None:
        if value is None or value == "":
            return None
        return validate_profile_name(value)

    @property
    def effective_log_dir(self) -> Path:
        """日志目录, 未显式配置时放在数据目录下."""
        return self.log_dir or self.data_dir / "logs"

    @property
    def effective_profiles_dir(self) -> Path:
        """多账号 profile 根目录, 未显式配置时放在数据目录下."""
        return self.profiles_dir or self.data_dir / "profiles"

    def resolve_profile_name(self, profile: str | None = None) -> str | None:
        """解析生效的 profile 名称, 未指定时回退到 default_profile."""
        selected = profile if profile is not None else self.default_profile
        if selected is None or selected == "":
            return None
        return validate_profile_name(selected)

    def resolve_profile_dir(self, profile: str | None = None) -> Path | None:
        """返回对应 profile 的 PIKPAK_DIR 路径, 未启用 profile 时返回 None."""
        name = self.resolve_profile_name(profile)
        if name is None:
            return None
        return (self.effective_profiles_dir / name).expanduser()

    def get_site_config(self, site: str) -> tuple[str, SiteConfig] | None:
        """按站点名查找配置（优先精确匹配, 否则忽略大小写匹配）."""
        if site in self.ytdlp_sites:
            return site, self.ytdlp_sites[site]
        lowered = site.lower()
        for key, cfg in self.ytdlp_sites.items():
            if key.lower() == lowered:
                return key, cfg
        return None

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
