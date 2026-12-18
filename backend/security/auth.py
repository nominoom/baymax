"""Local API authentication, Origin allowlist, and WebSocket guard for Baymax."""
from __future__ import annotations

import hmac
from typing import Mapping, Optional

from fastapi import Request, Response, WebSocket
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from backend.core.config import logger
from backend.security.credentials import get_or_create_api_token

COOKIE_NAME = "baymax_api_token"
TOKEN_HEADER = "X-Baymax-Token"

ALLOWED_ORIGINS: tuple[str, ...] = (
    "http://127.0.0.1:8420",
    "http://localhost:8420",
    "http://127.0.0.1:5173",
    "http://localhost:5173",
    "tauri://localhost",
    "http://tauri.localhost",
    "https://tauri.localhost",
)
ALLOWED_ORIGIN_SET = frozenset(ALLOWED_ORIGINS)

ALLOWED_HOSTS: list[str] = [
    "127.0.0.1",
    "localhost",
]

EXEMPT_API_PATHS = frozenset(
    {
        "/api/health",
        "/api/integrations/google/callback",
    }
)


def is_origin_allowed(origin: Optional[str]) -> bool:
    """Return True if an Origin header is explicitly allowlisted."""
    if not origin:
        return False
    return origin.strip().rstrip("/") in ALLOWED_ORIGIN_SET


def verify_api_token(candidate: Optional[str]) -> bool:
    """Constant-time verification against the per-install local API token."""
    if not candidate or not isinstance(candidate, str):
        return False
    expected = get_or_create_api_token()
    return hmac.compare_digest(candidate.strip(), expected)


def extract_token(headers: Mapping[str, str], cookies: Mapping[str, str]) -> Optional[str]:
    """Extract API token from Authorization Bearer header, X-Baymax-Token header, or HttpOnly cookie."""
    auth_header = headers.get("authorization") or headers.get("Authorization")
    if auth_header:
        parts = auth_header.strip().split(" ", 1)
        if len(parts) == 2 and parts[0].lower() == "bearer" and parts[1].strip():
            return parts[1].strip()

    x_token = headers.get("x-baymax-token") or headers.get(TOKEN_HEADER)
    if x_token and x_token.strip():
        return x_token.strip()

    cookie_token = cookies.get(COOKIE_NAME)
    if cookie_token and cookie_token.strip():
        return cookie_token.strip()

    return None


def _parse_cookie_header(raw_cookie: Optional[str]) -> dict[str, str]:
    cookies: dict[str, str] = {}
    if not raw_cookie:
        return cookies
    for segment in raw_cookie.split(";"):
        if "=" not in segment:
            continue
        k, v = segment.split("=", 1)
        key = k.strip()
        if key:
            cookies[key] = v.strip()
    return cookies


def is_same_origin_request(request: Request) -> bool:
    """Check whether a browser GET / request is same-origin (or direct local navigation)."""
    sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
    if sec_fetch_site == "cross-site":
        return False
    origin = request.headers.get("origin")
    if origin and not is_origin_allowed(origin):
        return False
    return True


def set_spa_auth_cookie(
    response: Response,
    request: Request,
    session_timeout_minutes: Optional[int] = None,
) -> None:
    """Attach the per-install API token as an HttpOnly, SameSite=Strict cookie on same-origin SPA load."""
    if not is_same_origin_request(request):
        return
    token = get_or_create_api_token()
    max_age: Optional[int] = None
    if session_timeout_minutes is not None and session_timeout_minutes > 0:
        max_age = int(session_timeout_minutes) * 60
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        max_age=max_age,
        path="/",
        httponly=True,
        samesite="strict",
        secure=False,
    )


async def authenticate_websocket(ws: WebSocket) -> bool:
    """Validate Origin allowlist (when present) and API token before accepting a WebSocket upgrade."""
    origin = ws.headers.get("origin")
    if origin is not None and not is_origin_allowed(origin):
        logger.warning(f"Rejected WebSocket {ws.url.path} from disallowed Origin: {origin}")
        await ws.close(code=1008, reason="Origin not allowed")
        return False

    token = extract_token(ws.headers, ws.cookies)
    if not verify_api_token(token):
        logger.warning(f"Rejected unauthenticated WebSocket connection to {ws.url.path}")
        await ws.close(code=1008, reason="Unauthorized")
        return False

    return True


class LocalAPIAuthMiddleware:
    """Pure ASGI middleware enforcing per-install API token on every /api/* route except allowlisted endpoints."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path: str = scope.get("path", "")
        method: str = (scope.get("method") or "GET").upper()

        # Allow CORS preflight OPTIONS and non-/api/* routes (e.g. SPA /, /assets)
        if method == "OPTIONS" or not path.startswith("/api/"):
            await self.app(scope, receive, send)
            return

        # Exempt /api/health and the Google OAuth loopback callback
        normalized_path = path.rstrip("/") or "/"
        if normalized_path in EXEMPT_API_PATHS:
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        cookies = _parse_cookie_header(headers.get("cookie"))
        token = extract_token(headers, cookies)

        if not verify_api_token(token):
            response = JSONResponse(
                status_code=401,
                content={"detail": "Unauthorized: valid Baymax API token required."},
            )
            await response(scope, receive, send)
            return

        await self.app(scope, receive, send)
