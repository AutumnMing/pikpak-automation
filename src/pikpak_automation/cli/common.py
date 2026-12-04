"""CLI 公共辅助函数与依赖工厂."""

from __future__ import annotations

import contextlib
import contextvars
import time
from collections.abc import AsyncIterator, Iterator

import typer
from sqlalchemy.exc import SQLAlchemyError

from ..adapters.pikpak.client import PikPakAuthenticationError, PikPakClient
from ..adapters.pikpak.executor import CommandExecutor, CommandExecutorError
from ..adapters.ytdlp import YtDlpError
from ..core.config import Settings, get_settings
from ..services.auth import AuthService, LoginFlowError
from ..storage import CatalogRepository, Database, JobRepository, SourceRepository

_active_profile: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "pk_active_profile",
    default=None,
)


def set_active_profile(profile: str | None) -> None:
    """设置当前 CLI 调用生效的 profile 名称."""
    _active_profile.set(profile)


def get_active_profile() -> str | None:
    """获取当前 CLI 调用生效的 profile 名称."""
    return _active_profile.get()


@contextlib.contextmanager
def command_errors() -> Iterator[None]:
    """统一捕获 CLI 命令执行异常并转换为退出码."""
    try:
        yield
    except PikPakAuthenticationError as exc:
        typer.secho(f"错误：{exc}", fg=typer.colors.RED, err=True)
        typer.secho("请先运行 'pk login' 完成登录", fg=typer.colors.YELLOW, err=True)
        raise typer.Exit(code=1) from exc
    except (
        CommandExecutorError,
        LoginFlowError,
        YtDlpError,
        OSError,
        SQLAlchemyError,
        ValueError,
    ) as exc:
        typer.secho(f"错误：{exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc


@contextlib.asynccontextmanager
async def job_repository(settings: Settings) -> AsyncIterator[JobRepository]:
    """初始化数据库并在退出时释放连接."""
    database = Database(settings.database_url)
    await database.init()
    try:
        yield JobRepository(database.session_factory)
    finally:
        await database.dispose()


@contextlib.asynccontextmanager
async def catalog_repository(settings: Settings) -> AsyncIterator[CatalogRepository]:
    """初始化数据库并返回本地索引仓储."""
    database = Database(settings.database_url)
    await database.init()
    try:
        yield CatalogRepository(database.session_factory)
    finally:
        await database.dispose()


@contextlib.asynccontextmanager
async def source_repository(settings: Settings) -> AsyncIterator[SourceRepository]:
    """初始化数据库并返回创作者订阅仓储."""
    database = Database(settings.database_url)
    await database.init()
    try:
        yield SourceRepository(database.session_factory)
    finally:
        await database.dispose()


def build_executor(settings: Settings, profile: str | None = None) -> CommandExecutor:
    """根据配置与 profile 构建 CommandExecutor."""
    selected = profile if profile is not None else get_active_profile()
    profile_dir = settings.resolve_profile_dir(selected)
    env: dict[str, str] | None = None
    if profile_dir is not None:
        profile_dir.mkdir(parents=True, exist_ok=True)
        env = {"PIKPAK_DIR": str(profile_dir)}
    return CommandExecutor(executable=settings.pikpak_cli_path, env=env)


def build_client(settings: Settings, profile: str | None = None) -> PikPakClient:
    """根据配置与 profile 构建 PikPakClient."""
    return PikPakClient(
        build_executor(settings, profile=profile),
        timeout=settings.pikpak_timeout,
    )


def build_auth_service(settings: Settings, profile: str | None = None) -> AuthService:
    """根据配置与 profile 构建 AuthService."""
    return AuthService(build_client(settings, profile=profile))


def sleep(seconds: float) -> None:
    """可被测试替换的阻塞等待."""
    time.sleep(seconds)


__all__ = [
    "build_auth_service",
    "build_client",
    "build_executor",
    "catalog_repository",
    "command_errors",
    "get_active_profile",
    "get_settings",
    "job_repository",
    "set_active_profile",
    "sleep",
    "source_repository",
]
