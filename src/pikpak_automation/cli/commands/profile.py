"""多账号 profile 管理子命令."""

from __future__ import annotations

import json
import shutil
from typing import Annotated, Any

import typer

from ...core.config import validate_profile_name
from .. import common

profile_app = typer.Typer(
    name="profile",
    help="多账号 profile 管理。",
    no_args_is_help=True,
)


@profile_app.command("ls")
def profile_ls(
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """列出本地已配置的账号 profile。"""
    with common.command_errors():
        settings = common.get_settings()
        base = settings.effective_profiles_dir
        items: list[dict[str, Any]] = []
        if base.is_dir():
            for entry in sorted(base.iterdir(), key=lambda p: p.name):
                if not entry.is_dir():
                    continue
                has_oauth = (entry / ".credentials.json").is_file()
                has_pat = (entry / ".pat.json").is_file()
                items.append(
                    {
                        "name": entry.name,
                        "path": str(entry),
                        "default": entry.name == settings.default_profile,
                        "has_credentials": has_oauth or has_pat,
                    }
                )
        if json_output:
            typer.echo(json.dumps(items, ensure_ascii=False, indent=2))
            return
        if not items:
            typer.echo("没有已配置的 profile（可通过 'pk --profile <名称> login' 创建）")
            return
        for item in items:
            marker = "*" if item["default"] else " "
            cred = "已登录凭证" if item["has_credentials"] else "无凭证"
            typer.echo(f"{marker} {item['name']:<16} {cred:<10} {item['path']}")


@profile_app.command("rm")
def profile_rm(
    name: Annotated[str, typer.Argument(help="要删除的 profile 名称")],
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """删除本地指定 profile 的凭证目录（不影响云端文件）。"""
    with common.command_errors():
        validate_profile_name(name)
        settings = common.get_settings()
        target = settings.effective_profiles_dir / name
        if not target.is_dir():
            raise ValueError(f"profile 不存在: {name}")
        shutil.rmtree(target)
        payload = {"removed": name, "path": str(target)}
        if json_output:
            typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))
            return
        typer.secho(f"已删除本地 profile：{name}", fg=typer.colors.GREEN)
