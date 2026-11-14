"""PikPak 登录会话流程管理。"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any, Protocol

from pydantic import BaseModel

from ..adapters.pikpak.client import PikPakAuthenticationError, PikPakClient, PikPakError
from ..adapters.pikpak.models import AccountInfo

logger = logging.getLogger(__name__)

_SUCCESS_STATUSES = frozenset({"success", "authorized", "complete"})
_PENDING_STATUSES = frozenset(
    {"", "pending", "authorization_pending", "waiting", "waiting_for_authorization"}
)
_SLOW_DOWN_STATUSES = frozenset({"slow_down"})
_EXPIRED_STATUSES = frozenset({"expired", "expired_token", "device_code_expired"})
_DENIED_STATUSES = frozenset({"denied", "access_denied", "rejected", "failed", "error"})

_PENDING_ERROR_CODES = frozenset({"AUTHORIZATION_PENDING", "PENDING"})
_SLOW_DOWN_ERROR_CODES = frozenset({"SLOW_DOWN"})
_EXPIRED_ERROR_CODES = frozenset({"EXPIRED_TOKEN", "DEVICE_CODE_EXPIRED"})
_DENIED_ERROR_CODES = frozenset({"ACCESS_DENIED", "AUTHORIZATION_DENIED", "AUTHORIZATION_DECLINED"})


class LoginFlowError(RuntimeError):
    """登录流程无法继续。"""


class LoginState(StrEnum):
    """登录会话状态。"""

    IDLE = "idle"
    PENDING = "pending"
    AUTHORIZED = "authorized"
    EXPIRED = "expired"
    FAILED = "failed"
    REAUTH_REQUIRED = "reauth_required"


class LoginSession(BaseModel):
    """服务内部保存的登录会话，包含不对外暴露的 device_code。"""

    state: LoginState = LoginState.IDLE
    flow: str = "device"
    device_code: str | None = None
    verification_uri: str | None = None
    user_code: str | None = None
    interval: int = 5
    expires_at: datetime | None = None
    next_poll_at: datetime | None = None
    session_label: str | None = None
    last_status: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    created_at: datetime
    updated_at: datetime


class LoginSessionView(BaseModel):
    """对外暴露的登录会话，不包含 device_code。"""

    state: LoginState = LoginState.IDLE
    flow: str = "device"
    verification_uri: str | None = None
    user_code: str | None = None
    interval: int | None = None
    expires_at: datetime | None = None
    next_poll_at: datetime | None = None
    session_label: str | None = None
    last_status: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    updated_at: datetime | None = None

    @classmethod
    def from_session(cls, session: LoginSession) -> LoginSessionView:
        """从内部会话生成安全视图。"""
        return cls(
            state=session.state,
            flow=session.flow,
            verification_uri=session.verification_uri,
            user_code=session.user_code,
            interval=session.interval,
            expires_at=session.expires_at,
            next_poll_at=session.next_poll_at,
            session_label=session.session_label,
            last_status=session.last_status,
            error_code=session.error_code,
            error_message=session.error_message,
            updated_at=session.updated_at,
        )

    @classmethod
    def idle(cls) -> LoginSessionView:
        """没有登录会话时的空状态。"""
        return cls(state=LoginState.IDLE)


class AuthStatus(BaseModel):
    """账号登录状态与当前登录会话。"""

    logged_in: bool
    account: AccountInfo | None = None
    session: LoginSessionView | None = None

    @property
    def reauth_required(self) -> bool:
        """是否需要重新授权。"""
        return self.session is not None and self.session.state is LoginState.REAUTH_REQUIRED


class LoginSessionStore(Protocol):
    """登录会话存储接口，便于后续替换为数据库实现。"""

    def load(self) -> LoginSession | None: ...

    def save(self, session: LoginSession) -> None: ...

    def clear(self) -> None: ...


class InMemoryLoginSessionStore:
    """单进程内存存储，进程重启后会话丢失。"""

    def __init__(self) -> None:
        self._session: LoginSession | None = None

    def load(self) -> LoginSession | None:
        return self._session.model_copy() if self._session is not None else None

    def save(self, session: LoginSession) -> None:
        self._session = session.model_copy()

    def clear(self) -> None:
        self._session = None


class AuthService:
    """管理 PikPak 设备登录的完整会话流程。"""

    def __init__(
        self,
        client: PikPakClient | None = None,
        *,
        store: LoginSessionStore | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._client = client or PikPakClient()
        self._store = store or InMemoryLoginSessionStore()
        self._clock = clock or _utcnow
        self._lock = threading.RLock()

    @property
    def client(self) -> PikPakClient:
        """底层 PikPak 客户端。"""
        return self._client

    def start_login(
        self,
        *,
        label: str | None = None,
        scopes: Sequence[str] | None = None,
        force: bool = False,
    ) -> LoginSessionView:
        """发起设备登录；已有有效会话时直接返回该会话。"""
        with self._lock:
            now = self._now()
            current = self._store.load()
            if (
                current is not None
                and current.state is LoginState.PENDING
                and current.expires_at is not None
                and current.expires_at > now
            ):
                return LoginSessionView.from_session(current)

            if not force:
                account = self._client.auth_status()
                if account.logged_in:
                    session = self._authorized_session(now, label=label)
                    self._store.save(session)
                    return LoginSessionView.from_session(session)

            data = self._client.start_device_login(label=label, scope=scopes)
            session = self._pending_session(data, label, now)
            self._store.save(session)
            logger.info("已发起 PikPak 设备登录，等待用户授权")
            return LoginSessionView.from_session(session)

    def poll_login(self, *, force: bool = False) -> LoginSessionView:
        """查询一次授权状态；未到轮询间隔时返回缓存状态。"""
        with self._lock:
            session = self._store.load()
            if session is None:
                return LoginSessionView.idle()
            now = self._now()
            if session.state is not LoginState.PENDING:
                return LoginSessionView.from_session(session)
            if session.expires_at is not None and now >= session.expires_at:
                return self._finish(
                    session,
                    LoginState.EXPIRED,
                    now,
                    error_code="DEVICE_CODE_EXPIRED",
                    error_message="设备码已过期，请重新发起登录",
                )
            if not force and session.next_poll_at is not None and now < session.next_poll_at:
                return LoginSessionView.from_session(session)
            if not session.device_code:
                return self._finish(
                    session,
                    LoginState.FAILED,
                    now,
                    error_code="INVALID_SESSION",
                    error_message="登录会话缺少 device_code",
                )

            try:
                data = self._client.poll_device_login(session.device_code)
            except PikPakError as exc:
                return self._handle_poll_error(session, now, exc)

            status = (_str_or_none(data.get("status")) or "").lower()
            if status in _SUCCESS_STATUSES:
                return self._authorize(session, now)
            if status in _SLOW_DOWN_STATUSES:
                return self._schedule_poll(session, now, session.interval + 5, last_status=status)
            if status in _EXPIRED_STATUSES:
                return self._finish(
                    session,
                    LoginState.EXPIRED,
                    now,
                    error_code="DEVICE_CODE_EXPIRED",
                    error_message="设备码已过期，请重新发起登录",
                    last_status=status,
                )
            if status in _DENIED_STATUSES:
                return self._finish(
                    session,
                    LoginState.FAILED,
                    now,
                    error_code="AUTHORIZATION_DENIED",
                    error_message="用户拒绝了授权，或授权失败",
                    last_status=status,
                )
            if status not in _PENDING_STATUSES:
                logger.warning("未知的登录轮询状态: %s", status)
            return self._schedule_poll(
                session, now, session.interval, last_status=status or "pending"
            )

    def get_status(self, *, auto_poll: bool = True) -> AuthStatus:
        """返回账号登录状态；pending 会话到期时会自动轮询一次。"""
        with self._lock:
            session = self._store.load()
            if auto_poll and session is not None and session.state is LoginState.PENDING:
                self.poll_login()
                session = self._store.load()

            try:
                account = self._client.auth_status()
            except PikPakAuthenticationError:
                account = None

            logged_in = bool(account and account.logged_in)
            now = self._now()
            if logged_in and (session is None or session.state is not LoginState.AUTHORIZED):
                session = self._authorized_session(now)
                self._store.save(session)
            elif not logged_in and session is not None and session.state is LoginState.AUTHORIZED:
                session = session.model_copy(
                    update={
                        "state": LoginState.REAUTH_REQUIRED,
                        "error_code": "UNAUTHENTICATED",
                        "error_message": "登录凭证已失效，请重新授权",
                        "updated_at": now,
                    }
                )
                self._store.save(session)

            view = LoginSessionView.from_session(session) if session is not None else None
            return AuthStatus(
                logged_in=logged_in,
                account=account if logged_in else None,
                session=view,
            )

    def ensure_authenticated(self) -> AccountInfo:
        """确认登录有效；失效时把会话标记为需要重新授权。"""
        with self._lock:
            try:
                return self._client.ensure_authenticated()
            except PikPakAuthenticationError:
                self._mark_reauth()
                raise

    def cancel_login(self) -> None:
        """取消当前待授权会话；已授权会话不受影响。"""
        with self._lock:
            session = self._store.load()
            if session is not None and session.state is LoginState.AUTHORIZED:
                return
            self._store.clear()
            logger.info("已取消 PikPak 登录会话")

    def logout(self) -> None:
        """退出登录并清空会话状态。"""
        with self._lock:
            self._client.logout()
            self._store.clear()
            logger.info("已退出 PikPak 登录")

    def _pending_session(
        self,
        data: dict[str, Any],
        label: str | None,
        now: datetime,
    ) -> LoginSession:
        device_code = _str_or_none(data.get("device_code"))
        verification_uri = _str_or_none(data.get("verification_uri"))
        if not device_code or not verification_uri:
            raise LoginFlowError("PikPak CLI 未返回 device_code 或 verification_uri")

        expires_in = max(1, _as_int(data.get("expires_in"), 300))
        interval = max(1, _as_int(data.get("interval"), 5))
        return LoginSession(
            state=LoginState.PENDING,
            flow=_str_or_none(data.get("flow")) or "device",
            device_code=device_code,
            verification_uri=verification_uri,
            user_code=_str_or_none(data.get("user_code")),
            interval=interval,
            expires_at=now + timedelta(seconds=expires_in),
            next_poll_at=now + timedelta(seconds=interval),
            session_label=_str_or_none(data.get("session_label")) or label,
            created_at=now,
            updated_at=now,
        )

    @staticmethod
    def _authorized_session(now: datetime, *, label: str | None = None) -> LoginSession:
        return LoginSession(
            state=LoginState.AUTHORIZED,
            session_label=label,
            created_at=now,
            updated_at=now,
        )

    def _handle_poll_error(
        self,
        session: LoginSession,
        now: datetime,
        exc: PikPakError,
    ) -> LoginSessionView:
        code = (exc.code or "").upper()
        if code in _PENDING_ERROR_CODES:
            return self._schedule_poll(session, now, session.interval, last_status="pending")
        if code in _SLOW_DOWN_ERROR_CODES:
            return self._schedule_poll(session, now, session.interval + 5, last_status="slow_down")
        if code in _EXPIRED_ERROR_CODES:
            return self._finish(
                session,
                LoginState.EXPIRED,
                now,
                error_code="DEVICE_CODE_EXPIRED",
                error_message="设备码已过期，请重新发起登录",
                last_status="expired",
            )
        if code in _DENIED_ERROR_CODES:
            return self._finish(
                session,
                LoginState.FAILED,
                now,
                error_code="AUTHORIZATION_DENIED",
                error_message="用户拒绝了授权，或授权失败",
                last_status="denied",
            )
        return self._finish(
            session,
            LoginState.FAILED,
            now,
            error_code=code or "POLL_FAILED",
            error_message=str(exc),
            last_status="failed",
        )

    def _authorize(self, session: LoginSession, now: datetime) -> LoginSessionView:
        try:
            account = self._client.auth_status()
        except PikPakError as exc:
            return self._finish(
                session,
                LoginState.FAILED,
                now,
                error_code=exc.code or "AUTH_STATUS_FAILED",
                error_message=str(exc),
                last_status="success",
            )
        if not account.logged_in:
            return self._finish(
                session,
                LoginState.FAILED,
                now,
                error_code="AUTH_STATUS_MISMATCH",
                error_message="CLI 报告授权成功，但账号仍未登录",
                last_status="success",
            )

        updated = session.model_copy(
            update={
                "state": LoginState.AUTHORIZED,
                "device_code": None,
                "verification_uri": None,
                "user_code": None,
                "expires_at": None,
                "next_poll_at": None,
                "last_status": "success",
                "error_code": None,
                "error_message": None,
                "updated_at": now,
            }
        )
        self._store.save(updated)
        logger.info("PikPak 登录成功")
        return LoginSessionView.from_session(updated)

    def _schedule_poll(
        self,
        session: LoginSession,
        now: datetime,
        interval: int,
        *,
        last_status: str | None,
    ) -> LoginSessionView:
        interval = max(1, interval)
        updated = session.model_copy(
            update={
                "interval": interval,
                "next_poll_at": now + timedelta(seconds=interval),
                "last_status": last_status,
                "updated_at": now,
            }
        )
        self._store.save(updated)
        return LoginSessionView.from_session(updated)

    def _finish(
        self,
        session: LoginSession,
        state: LoginState,
        now: datetime,
        *,
        error_code: str | None = None,
        error_message: str | None = None,
        last_status: str | None = None,
    ) -> LoginSessionView:
        updated = session.model_copy(
            update={
                "state": state,
                "device_code": None,
                "verification_uri": None,
                "user_code": None,
                "next_poll_at": None,
                "last_status": last_status or session.last_status,
                "error_code": error_code,
                "error_message": error_message,
                "updated_at": now,
            }
        )
        self._store.save(updated)
        if state is LoginState.EXPIRED:
            logger.info("PikPak 登录会话已过期")
        elif state is LoginState.FAILED:
            logger.warning("PikPak 登录失败: %s", error_code or "UNKNOWN")
        return LoginSessionView.from_session(updated)

    def _mark_reauth(self) -> None:
        now = self._now()
        session = self._store.load()
        if session is None:
            session = LoginSession(
                state=LoginState.REAUTH_REQUIRED,
                created_at=now,
                updated_at=now,
            )
        session = session.model_copy(
            update={
                "state": LoginState.REAUTH_REQUIRED,
                "error_code": "UNAUTHENTICATED",
                "error_message": "登录凭证已失效，请重新授权",
                "updated_at": now,
            }
        )
        self._store.save(session)
        logger.warning("PikPak 登录凭证已失效，需要重新授权")

    def _now(self) -> datetime:
        now = self._clock()
        return now if now.tzinfo is not None else now.replace(tzinfo=UTC)


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _as_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _str_or_none(value: Any) -> str | None:
    if value is None:
        return None
    return value if isinstance(value, str) else str(value)
