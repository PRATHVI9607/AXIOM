"""Auth endpoints: GitHub OAuth flow, local login, token refresh, API keys (PRD §8.5)."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import secrets
import zlib
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

import httpx
import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import RedirectResponse
from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from axiom.api.deps import get_owned_project
from axiom.core.config import Settings
from axiom.core.database import get_db, is_postgres
from axiom.core.security import (
    CurrentUser,
    app_settings,
    consume_refresh_jti,
    create_access_token,
    create_refresh_token,
    create_state_token,
    decode_token,
    generate_api_key,
    get_current_user,
    verify_password,
)
from axiom.models.api_models import (
    ApiKeyCreateRequest,
    ApiKeyCreateResponse,
    ApiKeyOut,
    LocalLoginRequest,
    RefreshRequest,
    TokenResponse,
    UserOut,
)
from axiom.models.db_models import ApiKey, LoginAttempt, User, canonical_email

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/auth", tags=["auth"])

GITHUB_AUTHORIZE = "https://github.com/login/oauth/authorize"
GITHUB_TOKEN = "https://github.com/login/oauth/access_token"  # noqa: S105
GITHUB_USER = "https://api.github.com/user"
GITHUB_ORGS = "https://api.github.com/user/orgs"
GITHUB_EMAILS = "https://api.github.com/user/emails"
_STATE_COOKIE = "axiom_oauth_state"

# bcrypt cost-12 hash of a throwaway string, verified when the email is unknown (timing parity).
_DUMMY_HASH = "$2b$12$waF3in1HF01H/8LmO1bItuyWH6ItyicsLLMVxCEkiwCrsJccpmRUS"
_LOGIN_WINDOW = timedelta(seconds=60)
# Failed password logins allowed per window. The last two are higher: a shared address must not
# lock out its other users quickly, nor a stranger the owner of an email.
_PAIR_LIMIT, _EMAIL_LIMIT, _IP_LIMIT = 10, 30, 60
_LOGIN_LOCK_NS = 0x41584C  # advisory-lock namespace of the limiter


def client_key(request: Request) -> str:
    """The client as the login limiter counts it: an IPv4 address or an IPv6 /64 (one subscriber).

    Behind a proxy this is the forwarded address, which uvicorn accepts only from the proxies in
    FORWARDED_ALLOW_IPS (default 127.0.0.1).
    """
    host = request.client.host if request.client else "unknown"
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host[:64]
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is None:
            return str(ipaddress.ip_network((ip, 64), strict=False))
        ip = ip.ipv4_mapped
    return str(ip)


async def _reserve_login(request: Request, email: str, db: AsyncSession) -> int:
    """Count one login attempt as failed and return its id (delete it on success); 429 over a limit.

    Written before the password is checked, so parallel guesses cannot all slip under the limit.
    Attempts live in the database, so every replica enforces the same limits. Attempts that share
    an address or an email are counted one after the other: a lock on both is held until the
    commit (SQLite: the DELETE takes the one write lock).
    """
    ip, email = client_key(request), email[:320]
    now = datetime.now(UTC)
    if is_postgres():
        # sorted, so that two attempts never wait for each other
        for key in sorted({zlib.crc32(k.encode()) - 2**31 for k in (f"ip {ip}", f"to {email}")}):
            await db.execute(
                text("SELECT pg_advisory_xact_lock(:ns, :key)"), {"ns": _LOGIN_LOCK_NS, "key": key}
            )
    await db.execute(delete(LoginAttempt).where(LoginAttempt.at < now - _LOGIN_WINDOW))
    by_ip, by_email = LoginAttempt.ip == ip, LoginAttempt.email == email
    pair, same_email, same_ip = (
        await db.execute(
            select(
                func.count().filter(by_ip, by_email),
                func.count().filter(by_email),
                func.count().filter(by_ip),
            )
        )
    ).one()
    if pair >= _PAIR_LIMIT or same_email >= _EMAIL_LIMIT or same_ip >= _IP_LIMIT:
        # not written: a refused attempt must not prolong the block
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Too many login attempts",
            headers={"Retry-After": str(int(_LOGIN_WINDOW.total_seconds()))},
        )
    attempt = LoginAttempt(ip=ip, email=email, at=now)
    db.add(attempt)
    await db.commit()
    return attempt.id


def _issue_tokens(user: User, settings: Settings) -> TokenResponse:
    access, expires_in = create_access_token(
        subject=f"user:{user.id}",
        claims={"username": user.username, "email": user.email, "roles": [user.role]},
        settings=settings,
    )
    refresh = create_refresh_token(f"user:{user.id}", settings)
    return TokenResponse(access_token=access, refresh_token=refresh, expires_in=expires_in)


@router.get("/login")
async def login(settings: Settings = Depends(app_settings)) -> RedirectResponse:
    """Redirect the browser to GitHub's OAuth consent screen."""
    if settings.auth_provider != "github" or not settings.github_client_id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "GitHub OAuth not configured")
    nonce = secrets.token_hex(16)
    query = urlencode(
        {
            "client_id": settings.github_client_id,
            "redirect_uri": f"{settings.base_url}/api/v1/auth/callback",
            "scope": "read:user user:email" + (" read:org" if settings.github_orgs else ""),
            "state": create_state_token(settings, nonce),
        }
    )
    resp = RedirectResponse(f"{GITHUB_AUTHORIZE}?{query}")
    resp.set_cookie(
        _STATE_COOKIE,
        nonce,
        max_age=600,
        httponly=True,
        samesite="lax",
        secure=settings.base_url.startswith("https"),
    )
    return resp


@router.get("/callback")
async def callback(
    request: Request,
    code: str,
    state: str,
    settings: Settings = Depends(app_settings),
    db: AsyncSession = Depends(get_db, scope="function"),
) -> RedirectResponse:
    """Verify `state`, exchange the GitHub code, upsert the user, issue AXIOM JWTs."""
    try:
        st = decode_token(state, settings, token_type="oauth_state")  # noqa: S106
    except jwt.InvalidTokenError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid OAuth state") from exc
    cookie = request.cookies.get(_STATE_COOKIE, "")
    if not cookie or not secrets.compare_digest(cookie, str(st.get("nonce", ""))):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "OAuth state does not match this browser")
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            token_resp = await client.post(
                GITHUB_TOKEN,
                headers={"Accept": "application/json"},
                data={
                    "client_id": settings.github_client_id,
                    "client_secret": settings.github_client_secret,
                    "code": code,
                },
            )
            access = token_resp.json().get("access_token")
            if not access:
                raise HTTPException(status.HTTP_401_UNAUTHORIZED, "GitHub token exchange failed")
            user_resp = await client.get(GITHUB_USER, headers={"Authorization": f"Bearer {access}"})
            gh = user_resp.json()
            github_id = str(gh["id"])
            orgs: list[str] = []
            if settings.github_orgs:
                org_resp = await client.get(
                    GITHUB_ORGS, headers={"Authorization": f"Bearer {access}"}
                )
                data = org_resp.json()
                if getattr(org_resp, "status_code", 200) != 200 or not isinstance(data, list):
                    raise HTTPException(status.HTTP_502_BAD_GATEWAY, "GitHub org lookup failed")
                orgs = [str(o.get("login", "")).lower() for o in data]
            mail_resp = await client.get(
                GITHUB_EMAILS, headers={"Authorization": f"Bearer {access}"}
            )
            email = _verified_email(mail_resp)
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        logger.warning("GitHub OAuth failed: %s", exc)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "GitHub OAuth failed") from exc

    login_name = str(gh.get("login", "unknown"))
    user = (await db.execute(select(User).where(User.github_id == github_id))).scalar_one_or_none()
    if user is None:
        users, allowed_orgs = settings.github_users, settings.github_orgs
        listed = login_name.lower() in users or bool(set(orgs) & set(allowed_orgs))
        # `axiom user add` is an invitation of its own, whatever the sign-up allowlist says;
        # only the verified owner of the address may claim it
        if email:
            user = await db.scalar(select(User).where(User.email == email))
        if user is not None:
            if user.github_id is not None:
                raise HTTPException(status.HTTP_409_CONFLICT, "An account with this email exists")
            user.github_id = github_id
        elif (users or allowed_orgs) and not listed:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "GitHub account is not allowed")
        elif listed or settings.open_signup:
            # GitHub's own no-reply form; the id keeps it unique when a login changes hands
            email = email or f"{github_id}+{login_name}@users.noreply.github.com"
            user = User(github_id=github_id, username=login_name, email=email, role="developer")
            db.add(user)
        else:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "New sign-ups are disabled")
    user.last_login = datetime.now(UTC)
    await db.flush()
    tokens = _issue_tokens(user, settings)
    frag = urlencode({"token": tokens.access_token})
    resp = RedirectResponse(f"{settings.frontend_url.rstrip('/')}/#{frag}")
    resp.delete_cookie(_STATE_COOKIE)
    return resp


def _verified_email(resp: httpx.Response) -> str | None:
    """The primary address GitHub verified, or None.

    The profile's `email` is not used: it is a display field, so it proves nothing.
    """
    data = resp.json() if resp.status_code == 200 else None
    if not isinstance(data, list):
        logger.warning("GitHub did not list the user's email addresses (%s)", resp.status_code)
        return None
    for item in data:
        if isinstance(item, dict) and item.get("primary") is True and item.get("verified") is True:
            return canonical_email(str(item.get("email") or "")) or None
    return None


@router.post("/local", response_model=TokenResponse)
async def local_login(
    body: LocalLoginRequest,
    request: Request,
    settings: Settings = Depends(app_settings),
    db: AsyncSession = Depends(get_db, scope="function"),
) -> TokenResponse:
    """Local password login (air-gapped mode / no OAuth)."""
    email = canonical_email(body.email)
    attempt_id = await _reserve_login(request, email, db)
    user = await db.scalar(select(User).where(User.email == email))
    # Always run one bcrypt check (off the event loop) so timing does not reveal known emails.
    stored = user.password_hash if user and user.password_hash else _DUMMY_HASH
    ok = await asyncio.get_running_loop().run_in_executor(
        None, verify_password, body.password, stored
    )
    if user is None or not user.password_hash or not ok:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid email or password")
    await db.execute(delete(LoginAttempt).where(LoginAttempt.id == attempt_id))
    user.last_login = datetime.now(UTC)
    return _issue_tokens(user, settings)


@router.post("/refresh", response_model=TokenResponse)
async def refresh(
    body: RefreshRequest,
    settings: Settings = Depends(app_settings),
    db: AsyncSession = Depends(get_db, scope="function"),
) -> TokenResponse:
    """Exchange a refresh token (JSON body) for a new access token and a rotated refresh token."""
    try:
        payload = decode_token(body.refresh_token, settings, token_type="refresh")  # noqa: S106
    except jwt.InvalidTokenError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid refresh token") from exc
    user = await db.get(User, str(payload.get("sub", "")).removeprefix("user:"))
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "User no longer exists")
    if not await consume_refresh_jti(db, payload):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Refresh token already used")
    return _issue_tokens(user, settings)


@router.get("/me", response_model=UserOut)
async def me(
    current: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db, scope="function"),
) -> UserOut:
    """Return the authenticated user's profile."""
    user = await db.get(User, current.user_id)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found")
    return UserOut(id=user.id, username=user.username, email=user.email, role=user.role)


@router.post("/apikeys", response_model=ApiKeyCreateResponse)
async def create_api_key(
    body: ApiKeyCreateRequest,
    current: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db, scope="function"),
    settings: Settings = Depends(app_settings),
) -> ApiKeyCreateResponse:
    """Create a CI/CD API key. The plaintext key is returned exactly once."""
    if current.via_api_key:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "API keys cannot mint API keys")
    if body.project_id:
        await get_owned_project(body.project_id, current, db, settings)
    raw, key_hash = generate_api_key()
    api_key = ApiKey(
        user_id=current.user_id,
        project_id=body.project_id,
        key_hash=key_hash,
        name=body.name,
    )
    db.add(api_key)
    await db.flush()
    return ApiKeyCreateResponse(id=api_key.id, name=api_key.name, api_key=raw)


@router.get("/apikeys", response_model=list[ApiKeyOut])
async def list_api_keys(
    current: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db, scope="function"),
) -> list[ApiKeyOut]:
    """List the caller's API keys (never the key material)."""
    if current.via_api_key:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "API keys cannot manage API keys")
    rows = (
        (await db.execute(select(ApiKey).where(ApiKey.user_id == current.user_id))).scalars().all()
    )
    return [
        ApiKeyOut(
            id=k.id,
            name=k.name,
            project_id=k.project_id,
            last_used=k.last_used,
            created_at=k.created_at,
        )
        for k in rows
    ]


@router.delete("/apikeys/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_api_key(
    key_id: str,
    current: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db, scope="function"),
) -> None:
    """Revoke one of the caller's API keys (404 if not theirs)."""
    if current.via_api_key:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "API keys cannot manage API keys")
    key = await db.get(ApiKey, key_id)
    if key is None or key.user_id != current.user_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "API key not found")
    await db.delete(key)
