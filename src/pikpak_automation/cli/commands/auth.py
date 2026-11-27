"""登录与账号状态命令."""

from __future__ import annotations

from typing import Annotated, NoReturn

import typer

from ...adapters.pikpak.executor import CommandExecutorError
from ...adapters.pikpak.models import AccountInfo
from ...services.auth import AuthService, AuthStatus, LoginFlowError, LoginSessionView, LoginState
from .. import common


def login(
    force: Annotated[
        bool,
        typer.Option("--force", help="已登录时也强制创建新会话"),
    ] = False,
    label: Annotated[
        str | None,
        typer.Option("--label", "-l", help="会话标签"),
    ] = None,
    scope: Annotated[
        list[str] | None,
        typer.Option("--scope", help="OAuth 权限范围，可重复传入"),
    ] = None,
) -> None:
    """通过设备码授权登录 PikPak。"""
    service = common.build_auth_service(common.get_settings())
    try:
        view = service.start_login(label=label, scopes=scope, force=force)
        if view.state is LoginState.AUTHORIZED:
            _print_account(service, "已登录")
            return

        if view.state is not LoginState.PENDING:
            _fail(view)
        if not view.verification_uri:
            typer.secho("PikPak CLI 未返回授权地址", fg=typer.colors.RED, err=True)
            raise typer.Exit(code=1)

        typer.echo("请在浏览器中打开以下地址完成授权：")
        typer.echo(f"  {view.verification_uri}")
        if view.user_code:
            typer.echo(f"用户码：{view.user_code}")
        if view.expires_at is not None:
            typer.echo(f"有效期至：{view.expires_at.astimezone():%Y-%m-%d %H:%M:%S}")
        typer.echo("等待授权...")

        while view.state is LoginState.PENDING:
            common.sleep(max(1.0, float(view.interval or 5)))
            view = service.poll_login()

        if view.state is LoginState.AUTHORIZED:
            _print_account(service, "登录成功")
            return
        _fail(view)
    except KeyboardInterrupt:
        service.cancel_login()
        typer.secho("已取消登录", fg=typer.colors.YELLOW, err=True)
        raise typer.Exit(code=130) from None
    except (CommandExecutorError, LoginFlowError) as exc:
        typer.secho(f"登录失败：{exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc


def status(
    json_output: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
) -> None:
    """查看登录状态与账号信息。"""
    with common.command_errors():
        info = common.build_auth_service(common.get_settings()).get_status()
        if json_output:
            typer.echo(info.model_dump_json(indent=2))
        elif info.logged_in:
            _print_account_info(info)
        else:
            typer.secho("未登录，请运行 'pk login'", fg=typer.colors.YELLOW, err=True)
        if not info.logged_in:
            raise typer.Exit(code=1)


def register(app: typer.Typer) -> None:
    """注册认证命令到根 Typer 应用."""
    app.command()(login)
    app.command()(status)


def _print_account(service: AuthService, message: str) -> None:
    try:
        info = service.get_status()
    except CommandExecutorError:
        typer.secho(message, fg=typer.colors.GREEN)
        return
    typer.secho(f"{message}：{_account_label(info.account)}", fg=typer.colors.GREEN)


def _print_account_info(info: AuthStatus) -> None:
    account = info.account
    typer.secho(f"已登录：{_account_label(account)}", fg=typer.colors.GREEN)
    if account is None:
        return
    if account.email:
        typer.echo(f"邮箱：{account.email}")
    if account.user_id:
        typer.echo(f"用户 ID：{account.user_id}")


def _account_label(account: AccountInfo | None) -> str:
    if account is None:
        return "未知账号"
    return account.name or account.email or account.user_id or "未知账号"


def _fail(view: LoginSessionView) -> NoReturn:
    detail = view.error_message or "未知错误"
    if view.error_code:
        detail = f"{detail}（{view.error_code}）"
    typer.secho(f"登录未完成：{detail}", fg=typer.colors.RED, err=True)
    raise typer.Exit(code=1)
