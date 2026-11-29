"""本机 Web UI 安全中间件: Host 校验与同源 CSRF 防护."""

from __future__ import annotations

import re
from urllib.parse import urlparse

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import PlainTextResponse, Response

_ALLOWED_HOST_RE = re.compile(
    r"^(127\.0\.0\.1|localhost|\[::1\])(:\d{1,5})?$",
    re.IGNORECASE,
)
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


class LocalOnlyMiddleware(BaseHTTPMiddleware):
    """限制只允许本机 Host 访问, 并对写请求校验同源 Origin/Referer."""

    async def dispatch(
        self,
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        host = request.headers.get("host", "").strip()
        if not host or not _ALLOWED_HOST_RE.match(host):
            return PlainTextResponse("Forbidden: invalid host", status_code=403)

        path = request.url.path
        if (
            request.method not in _SAFE_METHODS
            and path != "/health"
            and not path.startswith("/api/v1/")
        ):
            origin = request.headers.get("origin") or request.headers.get("referer")
            if not origin:
                return PlainTextResponse("Forbidden: missing origin", status_code=403)
            parsed = urlparse(origin)
            if parsed.scheme not in ("http", "https") or parsed.netloc.lower() != host.lower():
                return PlainTextResponse("Forbidden: cross-origin request", status_code=403)

        return await call_next(request)
