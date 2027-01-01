"""JWT issuing/verification, API-key hashing, and password helpers.

Uses RS256 when PEM keys are configured (production), else an HS256 dev secret.
"""

from __future__ import annotations

import hashlib
import ipaddress
import logging
import multiprocessing
import secrets
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

import bcrypt
import jwt
from cryptography.hazmat.primitives import serialization
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import HTTPConnection

from axiom.core.config import Settings, get_settings
from axiom.core.database import get_db
from axiom.models.db_models import ApiKey, RevokedToken, User

logger = logging.getLogger(__name__)

_bearer = HTTPBearer(auto_error=False)


# ── Passwords ────────────────────────────────────────────
def hash_password(password: str) -> str:
    """Return a bcrypt hash of the password."""
    # bcrypt hard-caps input at 72 bytes; truncate deterministically.
    return bcrypt.hashpw(password.encode()[:72], bcrypt.gensalt()).decode()


def verify_password(plain: str, hashed: str) -> bool:
    """Check a password against its bcrypt hash."""
    try:
        return bcrypt.checkpw(plain.encode()[:72], hashed.encode())
    except ValueError:
        return False


# ── API keys ─────────────────────────────────────────────
def generate_api_key() -> tuple[str, str]:
    """Return (plaintext_key, sha256_hash). Store only the hash."""
    raw = "axk_" + secrets.token_urlsafe(32)
    return raw, hash_api_key(raw)


def hash_api_key(raw: str) -> str:
    """SHA-256 hex digest of an API key (high-entropy, so no salt needed)."""
    return hashlib.sha256(raw.encode()).hexdigest()


# Startup validation ---------------------------------------
MIN_SECRET_LENGTH = 32  # RFC 7518: an HS256 key has at least 256 bits


def is_loopback(host: str) -> bool:
    """True if `host` binds only the local machine."""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def validate_startup(settings: Settings, host: str) -> None:
    """Fail fast on unsafe or broken auth configuration.

    Raises RuntimeError with an actionable message when RS256 keys are half-set or unparsable,
    when several workers would sign with different keys, when auth is on without allowed roots,
    or when others can reach the server without auth + RS256. Others can reach it when it binds
    beyond loopback or answers to a public name, which means a proxy fronts the loopback port.
    AXIOM_ALLOW_INSECURE=true lifts the last two only: broken keys, a short secret or unshared
    signing keys still stop the start.
    """
    if settings.web_concurrency > 1 and settings.database_url.startswith("sqlite"):
        raise RuntimeError(
            f"WEB_CONCURRENCY={settings.web_concurrency} with SQLite: SQLite allows one worker "
            "process. Unset WEB_CONCURRENCY or set DATABASE_URL to PostgreSQL."
        )
    try:
        priv, pub = settings.private_pem, settings.public_pem
    except OSError as exc:
        raise RuntimeError(f"Cannot read JWT key file: {exc}") from exc
    if bool(priv) != bool(pub):
        raise RuntimeError(
            "Only one RS256 key is configured. Set both AXIOM_JWT_PRIVATE_KEY and "
            "AXIOM_JWT_PUBLIC_KEY (or the *_PATH variants), or neither."
        )
    if priv:
        try:
            serialization.load_pem_private_key(priv.encode(), password=None)
            serialization.load_pem_public_key(pub.encode())
        except (ValueError, TypeError) as exc:
            raise RuntimeError(f"Invalid RS256 PEM key: {exc}") from exc
    elif settings.auth_required:
        _check_dev_secret(settings)
    names = [h for h in settings.host_list if not is_loopback(h)]
    exposed = not is_loopback(host) or bool(names)
    if not exposed and not settings.auth_required:
        return  # local single-user mode
    if settings.allow_insecure:
        logger.warning("AXIOM_ALLOW_INSECURE set: serving on %s without safeguards", host)
        return
    problems = []
    if settings.auth_required and not settings.allowed_root_list:
        problems.append("set AXIOM_ALLOWED_ROOTS (directories projects may live under)")
    if not settings.auth_required:
        problems.append("set AXIOM_AUTH_REQUIRED=true")
    if exposed and not priv:
        problems.append("configure RS256 keys (AXIOM_JWT_PRIVATE_KEY/AXIOM_JWT_PUBLIC_KEY)")
    if problems:
        if not is_loopback(host):
            what = f"Refusing to bind to non-loopback host {host!r}"
        elif names:
            what = f"Refusing to serve the public name {names[0]!r} (base URL or allowed hosts)"
        else:
            what = "Refusing to start a multi-user server"
        raise RuntimeError(
            f"{what}: " + " and ".join(problems) + ". AXIOM_ALLOW_INSECURE=true overrides."
        )


def _check_dev_secret(settings: Settings) -> None:
    """RuntimeError if the HS256 secret is guessable, or random in each of several workers."""
    if "jwt_dev_secret" in settings.model_fields_set:
        if len(settings.jwt_dev_secret) < MIN_SECRET_LENGTH:
            raise RuntimeError(
                f"AXIOM_JWT_DEV_SECRET needs at least {MIN_SECRET_LENGTH} characters: whoever "
                "guesses it can sign in as anyone. Unset it to get a random one."
            )
    # uvicorn exports nothing for `--workers N`, but its workers are spawned children
    elif settings.web_concurrency > 1 or multiprocessing.parent_process() is not None:
        raise RuntimeError(
            "Each worker process would sign tokens with its own random key, so logins would fail "
            "at random. Configure RS256 keys or set one AXIOM_JWT_DEV_SECRET (also for --reload)."
        )


# JWT ------------------------------------------------------
def _signing_key(settings: Settings) -> str:
    return settings.private_pem if settings.use_rs256 else settings.jwt_dev_secret


def _verify_key(settings: Settings) -> str:
    return settings.public_pem if settings.use_rs256 else settings.jwt_dev_secret


def _encode(payload: dict[str, Any], settings: Settings) -> str:
    return jwt.encode(payload, _signing_key(settings), algorithm=settings.jwt_algorithm)


def create_access_token(
    subject: str,
    claims: dict[str, Any] | None = None,
    settings: Settings | None = None,
) -> tuple[str, int]:
    """Create a signed access token. Returns (token, expires_in_seconds)."""
    settings = settings or get_settings()
    expires_in = settings.jwt_expiry_hours * 3600
    now = datetime.now(UTC)
    payload: dict[str, Any] = {
        "sub": subject,
        "iat": now,
        "exp": now + timedelta(seconds=expires_in),
        "type": "access",
        **(claims or {}),
    }
    return _encode(payload, settings), expires_in


def create_refresh_token(subject: str, settings: Settings | None = None) -> str:
    """Create a signed long-lived refresh token (never accepted as an access token)."""
    settings = settings or get_settings()
    now = datetime.now(UTC)
    payload = {
        "sub": subject,
        "iat": now,
        "exp": now + timedelta(days=settings.jwt_refresh_days),
        "type": "refresh",
        "jti": secrets.token_hex(16),
    }
    return _encode(payload, settings)


def create_state_token(settings: Settings | None = None, nonce: str | None = None) -> str:
    """Short-lived signed OAuth `state` value (CSRF protection)."""
    settings = settings or get_settings()
    now = datetime.now(UTC)
    payload = {
        "type": "oauth_state",
        "nonce": nonce or secrets.token_hex(8),
        "iat": now,
        "exp": now + timedelta(minutes=10),
    }
    return _encode(payload, settings)


def decode_token(
    token: str, settings: Settings | None = None, token_type: str | None = None
) -> dict[str, Any]:
    """Decode and validate a JWT; optionally require a `type` claim.

    Raises jwt.InvalidTokenError (incl. ExpiredSignatureError) on any failure.
    """
    settings = settings or get_settings()
    payload = jwt.decode(token, _verify_key(settings), algorithms=[settings.jwt_algorithm])
    if token_type is not None and payload.get("type") != token_type:
        raise jwt.InvalidTokenError(f"expected a {token_type} token")
    return payload


# Principal ------------------------------------------------
LOCAL_USER_ID = "local"


class CurrentUser:
    """Authenticated principal. `key_project_id` is set when an API key scoped it."""

    def __init__(self, user: User, key_project_id: str | None = None, via_api_key: bool = False):
        self.via_api_key = via_api_key
        self.user_id: str = user.id
        self.sub = f"user:{user.id}"
        self.username: str = user.username
        self.email: str = user.email
        self.role: str = user.role or "developer"
        self.roles: list[str] = [self.role]
        self.key_project_id = key_project_id

    @property
    def is_admin(self) -> bool:
        """True for the admin role."""
        return self.role == "admin"


async def ensure_local_user(db: AsyncSession) -> User:
    """Return the real `users` row for the auth-off local principal, creating it if needed."""
    user = await db.get(User, LOCAL_USER_ID)
    if user is not None:
        return user
    user = User(id=LOCAL_USER_ID, username="local", email="local@axiom.localhost", role="admin")
    try:
        async with db.begin_nested():
            db.add(user)
    except IntegrityError:  # lost a creation race
        existing = await db.get(User, LOCAL_USER_ID)
        if existing is None:
            raise
        return existing
    return user


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status.HTTP_401_UNAUTHORIZED, detail, headers={"WWW-Authenticate": "Bearer"}
    )


async def authenticate_token(token: str, settings: Settings, db: AsyncSession) -> CurrentUser:
    """Resolve an access JWT or `axk_` API key to a principal; raises 401 HTTPException."""
    if token.startswith("axk_"):
        key = (
            await db.execute(select(ApiKey).where(ApiKey.key_hash == hash_api_key(token)))
        ).scalar_one_or_none()
        if key is None:
            raise _unauthorized("Invalid API key")
        user = await db.get(User, key.user_id)
        if user is None:
            raise _unauthorized("API key owner no longer exists")
        key.last_used = datetime.now(UTC)
        return CurrentUser(user, key_project_id=key.project_id, via_api_key=True)
    try:
        payload = decode_token(token, settings, token_type="access")  # noqa: S106
    except jwt.ExpiredSignatureError as exc:
        raise _unauthorized("Token expired") from exc
    except jwt.InvalidTokenError as exc:
        raise _unauthorized("Invalid token") from exc
    user = await db.get(User, str(payload.get("sub", "")).removeprefix("user:"))
    if user is None:
        raise _unauthorized("User no longer exists")
    return CurrentUser(user)


def app_settings(conn: HTTPConnection) -> Settings:
    """Dependency: the settings the serving app was created with."""
    own: Settings | None = conn.app.state.settings
    return own or get_settings()


async def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    settings: Settings = Depends(app_settings),
    db: AsyncSession = Depends(get_db, scope="function"),
) -> CurrentUser:
    """Authenticate via Bearer JWT, Bearer `axk_` key, or `X-API-Key`; else 401.

    With `auth_required` off (loopback-only local mode) every request is the real
    `local` admin user row.
    """
    if not settings.auth_required:
        return CurrentUser(await ensure_local_user(db))
    token = credentials.credentials if credentials else request.headers.get("x-api-key", "")
    if not token:
        raise _unauthorized("Missing authentication credentials")
    return await authenticate_token(token, settings, db)


async def consume_refresh_jti(db: AsyncSession, payload: dict[str, Any]) -> bool:
    """Mark a refresh token's jti as used; False if it was already used (replay) or has none."""
    jti = payload.get("jti")
    if not jti:
        return False
    exp = datetime.fromtimestamp(int(payload["exp"]), UTC)
    try:
        async with db.begin_nested():
            db.add(RevokedToken(jti=str(jti), expires_at=exp))
    except IntegrityError:
        return False
    await db.execute(delete(RevokedToken).where(RevokedToken.expires_at < datetime.now(UTC)))
    return True


def is_public_bind(scope: Mapping[str, Any]) -> bool:
    """True unless the real listen address is a loopback IP; unknown scope fails closed."""
    server = scope.get("server")
    addr = str(server[0]) if server else ""
    if not addr:
        return True
    return not is_loopback(addr)  # hostnames other than "localhost" are unknown: public


class BindGuardMiddleware:
    """Pure-ASGI guard: refuse (503) when the real listening address is non-loopback and
    auth is off, no allowed roots are set or RS256 is missing (`validate_startup` cannot see
    `uvicorn --host ...`)."""

    def __init__(self, app: Any, settings: Settings | None = None) -> None:
        self.app = app
        self.settings = settings
        self._logged = False

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] in {"http", "websocket"}:
            settings = self.settings or get_settings()
            addr = (scope.get("server") or ("",))[0]
            problems: list[str] = []
            if not settings.allow_insecure and is_public_bind(scope):
                if not settings.auth_required:
                    problems.append("auth is disabled (set AXIOM_AUTH_REQUIRED=true)")
                if not settings.allowed_root_list:
                    problems.append("AXIOM_ALLOWED_ROOTS is empty")
                if not settings.use_rs256:
                    problems.append("RS256 keys are not configured")
            if problems:
                reason = "; ".join(problems)
                if not self._logged:
                    self._logged = True
                    logger.error(
                        "Listening on %s unsafely (%s): refusing all requests. Fix the "
                        "settings or bind to 127.0.0.1.",
                        addr,
                        reason,
                    )
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1013})
                    return
                body = f"AXIOM refuses to serve on a non-loopback address: {reason}.".encode()
                await send(
                    {
                        "type": "http.response.start",
                        "status": 503,
                        "headers": [(b"content-type", b"text/plain")],
                    }
                )
                await send({"type": "http.response.body", "body": body})
                return
        await self.app(scope, receive, send)
