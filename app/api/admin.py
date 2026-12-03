"""Admin endpoints under /admin/* (docs/api.md); all require an admin token.

`login_router` holds POST /admin/login, the only admin route without a token. Every other
admin route goes on `router`, whose `require_admin` dependency answers 401 without a valid
`Authorization: Bearer <token>`.
"""

import logging
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from app.auth import LoginThrottle, issue_token, password_matches, verify_token
from app.config import Settings
from app.privacy import client_hash

logger = logging.getLogger(__name__)

NOT_CONFIGURED = "Admin is not configured on this server."
_bearer = HTTPBearer(auto_error=False)


def login_throttle(settings: Settings) -> LoginThrottle:
    return LoginThrottle(
        settings.admin_login_max_attempts,
        timedelta(minutes=settings.admin_login_window_minutes),
    )


def _secrets(settings: Settings) -> tuple[str, str] | None:
    if settings.admin_password is None or settings.admin_token_secret is None:
        return None
    return (
        settings.admin_password.get_secret_value(),
        settings.admin_token_secret.get_secret_value(),
    )


def _client_key(request: Request, settings: Settings) -> str:
    """Throttle key: the HMAC of the client IP when CLIENT_HASH_SECRET is set (as in logs),
    else the IP itself, kept only in memory and never logged."""
    ip = request.client.host if request.client else "unknown"
    if settings.client_hash_secret is None:
        return ip
    return client_hash(ip, settings.client_hash_secret.get_secret_value())


async def require_admin(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> None:
    settings: Settings = request.app.state.settings
    secrets = _secrets(settings)
    if secrets is None:
        raise HTTPException(503, NOT_CONFIGURED)
    if (
        credentials is None
        or credentials.scheme.lower() != "bearer"
        or not verify_token(credentials.credentials, secrets[1], request.app.state.clock.now())
    ):
        raise HTTPException(
            401, "Sign in again.", headers={"WWW-Authenticate": 'Bearer realm="admin"'}
        )


login_router = APIRouter(prefix="/admin", tags=["admin"])
router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin)])


class LoginRequest(BaseModel):
    password: str = Field(min_length=1, max_length=256)


class LoginResponse(BaseModel):
    token: str


@login_router.post("/login")
async def login(body: LoginRequest, request: Request) -> LoginResponse:
    settings: Settings = request.app.state.settings
    secrets = _secrets(settings)
    if secrets is None:
        raise HTTPException(503, NOT_CONFIGURED)
    password, token_secret = secrets
    throttle: LoginThrottle = request.app.state.login_throttle
    now = request.app.state.clock.now()
    key = _client_key(request, settings)

    wait = throttle.retry_after(key, now)
    if wait is not None:
        raise HTTPException(
            429,
            "Too many failed sign-in attempts. Try again later.",
            headers={"Retry-After": str(wait)},
        )
    if not password_matches(body.password, password):
        throttle.record_failure(key, now)
        # The client hash only: never the IP or the password tried.
        logger.warning(
            "admin login failed",
            extra={"client_hash": key if settings.client_hash_secret is not None else None},
        )
        raise HTTPException(401, "Wrong password.")
    throttle.reset(key)
    issued = issue_token(token_secret, now, settings.admin_token_hours)
    logger.info("admin login", extra={"expires_at": issued.expires_at.isoformat()})
    return LoginResponse(token=issued.token)
