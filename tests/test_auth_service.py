"""AuthService 登录流程单元测试。"""

import unittest
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from pikpak_automation.adapters.pikpak.client import (
    PikPakAuthenticationError,
    PikPakClient,
    PikPakError,
)
from pikpak_automation.adapters.pikpak.executor import CommandResult
from pikpak_automation.adapters.pikpak.models import AccountInfo
from pikpak_automation.services.auth import (
    AuthService,
    LoginFlowError,
    LoginState,
)

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


class FakeClock:
    def __init__(self, now: datetime = NOW) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


class FakeClient(PikPakClient):
    def __init__(self) -> None:
        super().__init__()
        self.auth_info = AccountInfo(logged_in=False)
        self.start_response: dict[str, Any] = {
            "flow": "device",
            "device_code": "dc-123",
            "verification_uri": "https://example.com/device",
            "user_code": "ABCD-EFGH",
            "expires_in": 300,
            "interval": 2,
            "session_label": "server · pytest",
        }
        self.poll_responses: list[dict[str, Any] | Exception] = []
        self.start_calls: list[tuple[str | None, Sequence[str] | None]] = []
        self.poll_calls: list[str] = []
        self.auth_status_calls = 0
        self.logout_calls = 0

    def auth_status(self) -> AccountInfo:
        self.auth_status_calls += 1
        return self.auth_info

    def start_device_login(
        self,
        *,
        label: str | None = None,
        scope: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        self.start_calls.append((label, scope))
        return dict(self.start_response)

    def poll_device_login(self, device_code: str) -> dict[str, Any]:
        self.poll_calls.append(device_code)
        if not self.poll_responses:
            raise AssertionError("FakeClient 没有剩余的轮询响应")
        response = self.poll_responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def ensure_authenticated(self) -> AccountInfo:
        if not self.auth_info.logged_in:
            raise PikPakAuthenticationError("未登录", code="UNAUTHENTICATED")
        return self.auth_info

    def logout(self) -> CommandResult:
        self.logout_calls += 1
        self.auth_info = AccountInfo(logged_in=False)
        return CommandResult()


class AuthServiceTests(unittest.TestCase):
    def setUp(self):
        self.client = FakeClient()
        self.clock = FakeClock()
        self.service = AuthService(self.client, clock=self.clock)

    def test_start_login_returns_pending_view_without_device_code(self):
        view = self.service.start_login(label="test", scopes=["files:read"])

        self.assertEqual(view.state, LoginState.PENDING)
        self.assertEqual(view.verification_uri, "https://example.com/device")
        self.assertEqual(view.user_code, "ABCD-EFGH")
        self.assertEqual(view.interval, 2)
        self.assertEqual(view.expires_at, NOW + timedelta(seconds=300))
        self.assertNotIn("device_code", view.model_dump())
        self.assertEqual(self.client.start_calls, [("test", ["files:read"])])

    def test_start_login_reuses_active_pending_session(self):
        self.service.start_login()
        second = self.service.start_login()

        self.assertEqual(second.state, LoginState.PENDING)
        self.assertEqual(len(self.client.start_calls), 1)
        self.assertEqual(self.client.auth_status_calls, 1)

    def test_start_login_returns_authorized_when_already_logged_in(self):
        self.client.auth_info = AccountInfo(logged_in=True, name="tester")

        view = self.service.start_login(label="existing")

        self.assertEqual(view.state, LoginState.AUTHORIZED)
        self.assertEqual(view.session_label, "existing")
        self.assertEqual(self.client.start_calls, [])

    def test_start_login_force_creates_new_pending_session(self):
        self.client.auth_info = AccountInfo(logged_in=True)

        view = self.service.start_login(force=True)

        self.assertEqual(view.state, LoginState.PENDING)
        self.assertEqual(len(self.client.start_calls), 1)
        self.assertEqual(self.client.auth_status_calls, 0)

    def test_start_login_replaces_expired_pending_session(self):
        self.service.start_login()
        self.clock.advance(301)

        view = self.service.start_login()

        self.assertEqual(view.state, LoginState.PENDING)
        self.assertEqual(len(self.client.start_calls), 2)

    def test_start_login_requires_device_code(self):
        self.client.start_response = {"verification_uri": "https://example.com/device"}

        with self.assertRaises(LoginFlowError):
            self.service.start_login()

    def test_poll_respects_interval(self):
        self.service.start_login()
        self.clock.advance(1)

        view = self.service.poll_login()
        self.assertEqual(view.state, LoginState.PENDING)
        self.assertEqual(self.client.poll_calls, [])

        self.clock.advance(1)
        self.client.poll_responses.append({"status": "pending"})
        view = self.service.poll_login()

        self.assertEqual(view.state, LoginState.PENDING)
        self.assertEqual(self.client.poll_calls, ["dc-123"])

    def test_poll_success_authorizes_and_clears_device_data(self):
        self.service.start_login()
        self.clock.advance(2)
        self.client.poll_responses.append({"status": "success"})
        self.client.auth_info = AccountInfo(logged_in=True, name="tester")

        view = self.service.poll_login()

        self.assertEqual(view.state, LoginState.AUTHORIZED)
        self.assertIsNone(view.verification_uri)
        self.assertIsNone(view.user_code)
        self.assertIsNone(view.expires_at)
        self.assertEqual(view.last_status, "success")
        self.assertEqual(self.client.poll_calls, ["dc-123"])
        self.assertEqual(self.client.auth_status_calls, 2)

    def test_poll_denied_marks_failed(self):
        self.service.start_login()
        self.clock.advance(2)
        self.client.poll_responses.append({"status": "denied"})

        view = self.service.poll_login()

        self.assertEqual(view.state, LoginState.FAILED)
        self.assertEqual(view.error_code, "AUTHORIZATION_DENIED")
        self.assertEqual(view.last_status, "denied")

    def test_poll_expired_by_clock_skips_cli(self):
        self.service.start_login()
        self.clock.advance(301)

        view = self.service.poll_login()

        self.assertEqual(view.state, LoginState.EXPIRED)
        self.assertEqual(view.error_code, "DEVICE_CODE_EXPIRED")
        self.assertEqual(self.client.poll_calls, [])

    def test_poll_slow_down_increases_interval(self):
        self.service.start_login()
        self.clock.advance(2)
        self.client.poll_responses.append({"status": "slow_down"})

        view = self.service.poll_login()

        self.assertEqual(view.state, LoginState.PENDING)
        self.assertEqual(view.interval, 7)
        self.assertEqual(view.next_poll_at, self.clock.now + timedelta(seconds=7))

    def test_poll_pending_error_code_is_not_failure(self):
        self.service.start_login()
        self.clock.advance(2)
        self.client.poll_responses.append(
            PikPakError("authorization pending", code="AUTHORIZATION_PENDING")
        )

        view = self.service.poll_login()

        self.assertEqual(view.state, LoginState.PENDING)
        self.assertIsNone(view.error_code)
        self.assertEqual(view.last_status, "pending")

    def test_poll_unknown_error_marks_failed(self):
        self.service.start_login()
        self.clock.advance(2)
        self.client.poll_responses.append(PikPakError("boom", code="SERVER_ERROR"))

        view = self.service.poll_login()

        self.assertEqual(view.state, LoginState.FAILED)
        self.assertEqual(view.error_code, "SERVER_ERROR")
        assert view.error_message is not None
        self.assertIn("boom", view.error_message)

    def test_get_status_triggers_due_poll(self):
        self.service.start_login()
        self.clock.advance(2)
        self.client.poll_responses.append({"status": "pending"})

        status = self.service.get_status()

        self.assertFalse(status.logged_in)
        self.assertEqual(len(self.client.poll_calls), 1)
        assert status.session is not None
        self.assertEqual(status.session.state, LoginState.PENDING)

    def test_get_status_creates_authorized_session_when_logged_in(self):
        self.client.auth_info = AccountInfo(logged_in=True)

        status = self.service.get_status(auto_poll=False)

        self.assertTrue(status.logged_in)
        assert status.session is not None
        self.assertEqual(status.session.state, LoginState.AUTHORIZED)

    def test_get_status_marks_reauth_required_when_revoked(self):
        self.client.auth_info = AccountInfo(logged_in=True)
        self.service.start_login()
        self.client.auth_info = AccountInfo(logged_in=False)

        status = self.service.get_status(auto_poll=False)

        self.assertFalse(status.logged_in)
        assert status.session is not None
        self.assertEqual(status.session.state, LoginState.REAUTH_REQUIRED)
        self.assertTrue(status.reauth_required)

    def test_ensure_authenticated_marks_reauth_required(self):
        self.client.auth_info = AccountInfo(logged_in=True)
        self.service.start_login()
        self.client.auth_info = AccountInfo(logged_in=False)

        with self.assertRaises(PikPakAuthenticationError):
            self.service.ensure_authenticated()

        status = self.service.get_status(auto_poll=False)
        assert status.session is not None
        self.assertEqual(status.session.state, LoginState.REAUTH_REQUIRED)

    def test_cancel_login_clears_pending_session(self):
        self.service.start_login()

        self.service.cancel_login()

        status = self.service.get_status(auto_poll=False)
        self.assertIsNone(status.session)

    def test_logout_calls_client_and_clears_session(self):
        self.client.auth_info = AccountInfo(logged_in=True)
        self.service.start_login()

        self.service.logout()

        self.assertEqual(self.client.logout_calls, 1)
        status = self.service.get_status(auto_poll=False)
        self.assertFalse(status.logged_in)
        self.assertIsNone(status.session)


if __name__ == "__main__":
    unittest.main()
