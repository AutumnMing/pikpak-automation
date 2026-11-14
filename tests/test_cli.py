"""pk CLI 单元测试。"""

import unittest
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any
from unittest.mock import patch

from typer.testing import CliRunner, Result

from pikpak_automation.adapters.pikpak.client import PikPakError
from pikpak_automation.adapters.pikpak.models import AccountInfo
from pikpak_automation.cli.main import app
from pikpak_automation.services.auth import (
    AuthStatus,
    LoginSessionView,
    LoginState,
)

runner = CliRunner()


def _pending(interval: int = 1) -> LoginSessionView:
    return LoginSessionView(
        state=LoginState.PENDING,
        verification_uri="https://example.com/activate",
        user_code="ABCD-EFGH",
        interval=interval,
        expires_at=datetime(2026, 1, 1, 12, 5, tzinfo=UTC),
    )


def _authorized() -> LoginSessionView:
    return LoginSessionView(state=LoginState.AUTHORIZED, last_status="success")


def _failed() -> LoginSessionView:
    return LoginSessionView(
        state=LoginState.FAILED,
        error_code="AUTHORIZATION_DENIED",
        error_message="授权被拒绝",
    )


def _expired() -> LoginSessionView:
    return LoginSessionView(
        state=LoginState.EXPIRED,
        error_code="DEVICE_CODE_EXPIRED",
        error_message="设备码已过期",
    )


def _status(name: str = "tester") -> AuthStatus:
    return AuthStatus(
        logged_in=True,
        account=AccountInfo(logged_in=True, name=name),
        session=_authorized(),
    )


def _output(result: Result) -> str:
    return result.output + getattr(result, "stderr", "")


class FakeAuthService:
    def __init__(
        self,
        start_view: LoginSessionView,
        poll_views: Sequence[LoginSessionView] = (),
        status: AuthStatus | None = None,
        start_error: Exception | None = None,
    ) -> None:
        self.start_view = start_view
        self.poll_views = list(poll_views)
        self.status = status or AuthStatus(logged_in=False)
        self.start_error = start_error
        self.start_kwargs: dict[str, Any] | None = None
        self.poll_calls = 0
        self.cancel_calls = 0

    def start_login(
        self,
        *,
        label: str | None = None,
        scopes: Sequence[str] | None = None,
        force: bool = False,
    ) -> LoginSessionView:
        self.start_kwargs = {"label": label, "scopes": scopes, "force": force}
        if self.start_error is not None:
            raise self.start_error
        return self.start_view

    def poll_login(self) -> LoginSessionView:
        self.poll_calls += 1
        if not self.poll_views:
            raise AssertionError("FakeAuthService 没有剩余的轮询响应")
        return self.poll_views.pop(0)

    def get_status(self) -> AuthStatus:
        return self.status

    def cancel_login(self) -> None:
        self.cancel_calls += 1


class CliTests(unittest.TestCase):
    def invoke(self, args: Sequence[str], fake: FakeAuthService) -> Result:
        with (
            patch("pikpak_automation.cli.main.AuthService", return_value=fake),
            patch("pikpak_automation.cli.main._sleep"),
        ):
            return runner.invoke(app, list(args))

    def test_help_lists_login_command(self):
        result = runner.invoke(app, ["--help"])

        self.assertEqual(result.exit_code, 0)
        self.assertIn("login", result.output)

    def test_login_success(self):
        fake = FakeAuthService(
            _pending(interval=2),
            [_pending(interval=2), _authorized()],
            _status(),
        )

        result = self.invoke(
            [
                "login",
                "--label",
                "test",
                "--scope",
                "files:read",
                "--scope",
                "cloud_download",
            ],
            fake,
        )
        output = _output(result)

        self.assertEqual(result.exit_code, 0, output)
        self.assertIn("https://example.com/activate", output)
        self.assertIn("ABCD-EFGH", output)
        self.assertIn("登录成功", output)
        self.assertIn("tester", output)
        self.assertEqual(
            fake.start_kwargs,
            {
                "label": "test",
                "scopes": ["files:read", "cloud_download"],
                "force": False,
            },
        )
        self.assertEqual(fake.poll_calls, 2)

    def test_login_already_authorized(self):
        fake = FakeAuthService(_authorized(), [], _status())

        result = self.invoke(["login"], fake)
        output = _output(result)

        self.assertEqual(result.exit_code, 0, output)
        self.assertIn("已登录", output)
        self.assertIn("tester", output)
        self.assertEqual(fake.poll_calls, 0)

    def test_login_expired_returns_failure(self):
        fake = FakeAuthService(_pending(), [_expired()], AuthStatus(logged_in=False))

        result = self.invoke(["login"], fake)
        output = _output(result)

        self.assertEqual(result.exit_code, 1, output)
        self.assertIn("设备码已过期", output)
        self.assertEqual(fake.poll_calls, 1)

    def test_login_denied_returns_failure(self):
        fake = FakeAuthService(_pending(), [_failed()], AuthStatus(logged_in=False))

        result = self.invoke(["login"], fake)
        output = _output(result)

        self.assertEqual(result.exit_code, 1, output)
        self.assertIn("授权被拒绝", output)
        self.assertIn("AUTHORIZATION_DENIED", output)

    def test_login_ctrl_c_cancels(self):
        fake = FakeAuthService(_pending(), [_pending()], AuthStatus(logged_in=False))
        with (
            patch("pikpak_automation.cli.main.AuthService", return_value=fake),
            patch("pikpak_automation.cli.main._sleep", side_effect=KeyboardInterrupt),
        ):
            result = runner.invoke(app, ["login"])
        output = _output(result)

        self.assertEqual(result.exit_code, 130, output)
        self.assertEqual(fake.cancel_calls, 1)
        self.assertIn("已取消登录", output)

    def test_login_force_flag(self):
        fake = FakeAuthService(_pending(), [_authorized()], _status())

        result = self.invoke(["login", "--force"], fake)

        self.assertEqual(result.exit_code, 0)
        assert fake.start_kwargs is not None
        self.assertTrue(fake.start_kwargs["force"])

    def test_login_error_is_reported(self):
        fake = FakeAuthService(
            _pending(),
            start_error=PikPakError("network down", code="NETWORK_ERROR"),
        )

        result = self.invoke(["login"], fake)
        output = _output(result)

        self.assertEqual(result.exit_code, 1, output)
        self.assertIn("登录失败", output)
        self.assertIn("network down", output)


if __name__ == "__main__":
    unittest.main()
