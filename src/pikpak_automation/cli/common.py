"""CLI 公共辅助函数与依赖工厂."""

from __future__ import annotations

import contextlib
import time
from collections.abc import AsyncIterator, Iterator

import typer
from sqlalchemy.exc import SQLAlchemyError

from ..adapters.pikpak.client import PikPakAuthenticationError, PikPakClient
from ..adapters.pikpak.executor import CommandExecutor, CommandExecutorError
from ..core.config import Settings, get_settings
from ..services.auth import AuthService, LoginFlowError
from ..storage import Database, JobRepository


@contextlib.contextmanager
def command_errors() -> Iterator[None]:
    """统一捕获 CLI 命令执行异常并转换为退出码."""
    try:
        yield
    except PikPakAuthenticationError as exc:
        typer.secho(f"错误：{exc}", fg=typer.colors.RED, err=True)
        typer.secho("请先运行 'pk login' 完成登录", fg=typer.colors.YELLOW, err=True)
        raise typer.Exit(code=1) from exc
    except (CommandExecutorError, LoginFlowError, OSError, SQLAlchemyError, ValueError) as exc:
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


def build_client(settings: Settings) -> PikPakClient:
    """根据配置构建 PikPakClient."""
    executor = CommandExecutor(executable=settings.pikpak_cli_path)
    return PikPakClient(executor, timeout=settings.pikpak_timeout)


def build_auth_service(settings: Settings) -> AuthService:
    """根据配置构建 AuthService."""
    return AuthService(build_client(settings))


def sleep(seconds: float) -> None:
    """可被测试替换的阻塞等待."""
    time.sleep(seconds)


__all__ = [
    "build_auth_service",
    "build_client",
    "command_errors",
    "get_settings",
    "job_repository",
    "sleep",
]
