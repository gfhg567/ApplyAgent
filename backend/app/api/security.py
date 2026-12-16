"""Localhost security middleware: Host/Origin anti-CSRF & random session token auth (ADR-006)."""

from __future__ import annotations

import hmac
import secrets
import uuid
from urllib.parse import urlsplit

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

_ALLOWED_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}


def generate_session_token() -> str:
    """Generate a high-entropy per-startup local session token."""
    return secrets.token_urlsafe(32)


def _extract_hostname(host_header: str) -> str:
    raw = host_header.strip().lower()
    if not raw:
        return ""
    if raw.startswith("["):
        end = raw.find("]")
        return raw[: end + 1] if end != -1 else raw
    return raw.split(":", 1)[0]


def validate_host_header(
    host_header: str | None, *, allow_testserver: bool = False
) -> bool:
    if not host_header:
        return False
    hostname = _extract_hostname(host_header)
    allowed = set(_ALLOWED_LOOPBACK_HOSTS)
    if allow_testserver:
        allowed.add("testserver")
    return hostname in allowed


def validate_origin_header(
    origin_header: str | None,
    *,
    extra_allowed_origins: set[str] | None = None,
) -> bool:
    """Allow omitted Origin (non-browser local clients) or strictly loopback/explicit desktop origins."""
    if origin_header is None or origin_header == "":
        return True
    raw = origin_header.strip()
    if raw.lower() == "null":
        return False
    if extra_allowed_origins and raw in extra_allowed_origins:
        return True
    parsed = urlsplit(raw)
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower()
    return host in {"127.0.0.1", "localhost", "::1"}


def _error_json(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={
            "error": {
                "code": code,
                "message": message,
                "retryable": False,
                "trace_id": f"tr-{uuid.uuid4().hex[:12]}",
            }
        },
    )


class LocalSecurityMiddleware(BaseHTTPMiddleware):
    """Enforces Host/Origin validation and Bearer/X-ApplyAgent-Token auth on /api/v1/*."""

    def __init__(
        self,
        app,
        *,
        session_token: str,
        allow_testserver_host: bool = False,
        extra_allowed_origins: set[str] | None = None,
    ) -> None:
        super().__init__(app)
        self._session_token = session_token
        self._allow_testserver_host = allow_testserver_host
        self._extra_allowed_origins = set(extra_allowed_origins or set())

    async def dispatch(self, request: Request, call_next):
        # 1. Host header validation (DNS rebinding protection)
        if not validate_host_header(
            request.headers.get("host"), allow_testserver=self._allow_testserver_host
        ):
            return _error_json(
                403,
                "POLICY_DENIED",
                "Forbidden Host header: ApplyAgent API accepts loopback requests only",
            )

        # 2. Origin header validation (anti-cross-site webpage call to local API)
        if not validate_origin_header(
            request.headers.get("origin"),
            extra_allowed_origins=self._extra_allowed_origins,
        ):
            return _error_json(
                403,
                "POLICY_DENIED",
                "Forbidden Origin header: external web origins cannot access ApplyAgent local API",
            )

        # 3. Session token validation on all /api/v1/* endpoints
        if request.url.path.startswith("/api/v1"):
            presented = ""
            auth = request.headers.get("authorization") or ""
            if auth.lower().startswith("bearer "):
                presented = auth[7:].strip()
            else:
                presented = (request.headers.get("x-applyagent-token") or "").strip()

            if not presented or not hmac.compare_digest(presented, self._session_token):
                return _error_json(
                    401,
                    "AUTH_REQUIRED",
                    "Missing or invalid ApplyAgent local session token",
                )

        return await call_next(request)
