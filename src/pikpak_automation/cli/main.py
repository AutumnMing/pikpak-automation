"""pikpak-automation 命令行入口."""

from __future__ import annotations

import contextlib
import sys
from typing import Annotated

import typer

from ..core.config import get_settings, validate_profile_name
from ..core.logging import configure_logging
from . import common
from .commands import auth, files, runtime
from .commands.catalog import catalog_app
from .commands.compress import compress_app
from .commands.cron import cron_app
from .commands.jobs import jobs_app
from .commands.profile import profile_app
from .commands.share import share_app
from .commands.source import source_app
from .commands.task import task_app
from .commands.trash import trash_app

app = typer.Typer(
    name="pk",
    help="PikPak 网盘自动化命令行。",
    no_args_is_help=True,
)


@app.callback()
def main(
    profile: Annotated[
        str | None,
        typer.Option("--profile", help="多账号 profile 名称（隔离 PIKPAK_DIR）"),
    ] = None,
) -> None:
    if profile is not None:
        try:
            validate_profile_name(profile)
        except ValueError as exc:
            typer.secho(f"错误：{exc}", fg=typer.colors.RED, err=True)
            raise typer.Exit(code=1) from exc
    common.set_active_profile(profile)


# ---- 命令分组 (主命令 10 个) ----
# 常用: login / status
auth.register(app)

# file: 文件管理 (ls/get/find/tree/du/sync/upload/download/mkdir/mv/cp/rename/rm) + trash
file_app = typer.Typer(name="file", help="云端文件管理（含回收站 trash）。", no_args_is_help=True)
files.register(file_app)
file_app.add_typer(trash_app, name="trash")
app.add_typer(file_app, name="file")

# 云端: task(离线下载) / share(分享) / catalog(索引) / compress(压缩)
app.add_typer(task_app, name="task")
app.add_typer(share_app, name="share")
app.add_typer(catalog_app, name="catalog")
app.add_typer(compress_app, name="compress")
app.add_typer(source_app, name="source")

# job: 本地异步任务队列 + 定时任务 (cron)
jobs_app.add_typer(cron_app, name="cron")
app.add_typer(jobs_app, name="job")

# server: 常驻进程 (worker/api/serve)
server_app = typer.Typer(
    name="server", help="常驻服务：worker / api / serve。", no_args_is_help=True
)
runtime.register(server_app)
app.add_typer(server_app, name="server")

app.add_typer(profile_app, name="profile")
app.command()(runtime.gui)

# ---- 旧命令兼容别名（隐藏，不出现在 --help）----
_before = len(app.registered_commands)
files.register(app)
runtime.register(app)
for _cmd in app.registered_commands[_before:]:
    _cmd.hidden = True
app.add_typer(jobs_app, name="jobs", hidden=True)
app.add_typer(cron_app, name="cron", hidden=True)
app.add_typer(trash_app, name="trash", hidden=True)


def run() -> None:
    """命令行入口, 统一输出编码并初始化日志."""
    _configure_output()
    settings = get_settings()
    configure_logging(settings)
    app()


def _configure_output() -> None:
    for stream in (sys.stdout, sys.stderr):
        if stream.isatty():
            continue
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            with contextlib.suppress(OSError, ValueError):
                reconfigure(encoding="utf-8", errors="replace")
