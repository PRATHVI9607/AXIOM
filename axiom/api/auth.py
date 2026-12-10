"""Auth endpoints: GitHub OAuth flow, local login, token refresh, API keys (PRD §8.5)."""

from __future__ import annotations

import asyncio
import logging
import secrets
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

import httpx
import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import RedirectResponse
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from axiom.api.deps import get_owned_project
from axiom.core.config import Settings, get_settings
from axiom.core.database import get_db
from axiom.core.security import (
    CurrentUser,
    consume_refresh_jti,
    create_access_token,
    create_refresh_token,
    create_state_token,
    decode_token,
    generate_api_key,
    get_current_user,
    is_public_bind,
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
from axiom.models.db_models import ApiKey, LoginAttempt, User

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/auth", tags=["auth"])

GITHUB_AUTHORIZE = "https://github.com/login/oauth/authorize"
GITHUB_TOKEN = "https://github.com/login/oauth/access_token"  # noqa: S105
GITHUB_USER = "https://api.github.com/user"
GITHUB_ORGS = "https://api.github.com/user/orgs"
_STATE_COOKIE = "axiom_oauth_state"

# bcrypt cost-12 hash of a throwaway string, verified when the email is unknown (timing parity).
_DUMMY_HASH = "$2b$12$waF3in1HF01H/8LmO1bItuyWH6ItyicsLLMVxCEkiwCrsJccpmRUS"
_LOGIN_LIMIT, _LOGIN_WINDOW = 10, timedelta(seconds=60)


async def _rate_limit_login(request: Request, email: str, db: AsyncSession) -> None:
    """Sliding-window limit on password login attempts per (client IP, email); 429 when exceeded.

    Keyed by email too so one noisy client behind a shared proxy IP cannot lock out everyone.

    Attempts live in the database, so every replica enforces the same limit.
    """
    ip = (request.client.host if request.client else "unknown")[:64]
    email = email.strip().lower()[:320]
    now = datetime.now(UTC)
    cutoff = now - _LOGIN_WINDOW
    await db.execute(delete(LoginAttempt).where(LoginAttempt.at < cutoff))
    recent = await db.scalar(
        select(func.count())
        .select_from(LoginAttempt)
        .where(LoginAttempt.ip == ip, LoginAttempt.email == email)
    )
    if (recent or 0) >= _LOGIN_LIMIT:
        await db.commit()
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Too many login attempts",
            headers={"Retry-After": str(int(_LOGIN_WINDOW.total_seconds()))},
        )
    db.add(LoginAttempt(ip=ip, email=email, at=now))
    await db.commit()


def _issue_tokens(user: User) -> TokenResponse:
    access, expires_in = create_access_token(
        subject=f"user:{user.id}",
        claims={"username": user.username, "email": user.email, "roles": [user.role]},
    )
    refresh = create_refresh_token(subject=f"user:{user.id}")
    return TokenResponse(access_token=access, refresh_token=refresh, expires_in=expires_in)


@router.get("/login")
async def login(settings: Settings = Depends(get_settings)) -> RedirectResponse:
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
    settings: Settings = Depends(get_settings),
    db: AsyncSession = Depends(get_db),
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
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        logger.warning("GitHub OAuth failed: %s", exc)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "GitHub OAuth failed") from exc

    login_name = str(gh.get("login", "unknown"))
    user = (await db.execute(select(User).where(User.github_id == github_id))).scalar_one_or_none()
    if user is None:
        _check_signup_allowed(settings, request, login_name, orgs)
        email = gh.get("email") or f"{login_name}@users.noreply.github.com"
        existing = (await db.execute(select(User).where(User.email == email))).scalar_one_or_none()
        if existing is not None and existing.github_id is None and gh.get("email"):
            user = existing  # link by verified GitHub email
            user.github_id = github_id
        elif existing is not None:
            raise HTTPException(status.HTTP_409_CONFLICT, "An account with this email exists")
        else:
            user = User(github_id=github_id, username=login_name, email=email, role="developer")
            db.add(user)
    user.last_login = datetime.now(UTC)
    await db.flush()
    tokens = _issue_tokens(user)
    frag = urlencode({"token": tokens.access_token})
    resp = RedirectResponse(f"{settings.frontend_url.rstrip('/')}/#{frag}")
    resp.delete_cookie(_STATE_COOKIE)
    return resp


def _check_signup_allowed(
    settings: Settings, request: Request, login_name: str, orgs: list[str]
) -> None:
    """Gate new GitHub sign-ups: allowlists if set; closed on non-loopback servers if unset."""
    users, allowed_orgs = settings.github_users, settings.github_orgs
    if not users and not allowed_orgs:
        if not is_public_bind(request.scope):
            return
        raise HTTPException(status.HTTP_403_FORBIDDEN, "New sign-ups are disabled")
    if login_name.lower() in users or set(orgs) & set(allowed_orgs):
        return
    raise HTTPException(status.HTTP_403_FORBIDDEN, "GitHub account is not allowed")


@router.post("/local", response_model=TokenResponse)
async def local_login(
    body: LocalLoginRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> TokenResponse:
    """Local password login (air-gapped mode / no OAuth)."""
    await _rate_limit_login(request, body.email, db)
    result = await db.execute(select(User).where(User.email == body.email))
    user = result.scalar_one_or_none()
    # Always run one bcrypt check (off the event loop) so timing does not reveal known emails.
    stored = user.password_hash if user and user.password_hash else _DUMMY_HASH
    ok = await asyncio.get_running_loop().run_in_executor(
        None, verify_password, body.password, stored
    )
    if user is None or not user.password_hash or not ok:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid email or password")
    user.last_login = datetime.now(UTC)
    return _issue_tokens(user)


@router.post("/refresh", response_model=TokenResponse)
async def refresh(
    body: RefreshRequest,
    settings: Settings = Depends(get_settings),
    db: AsyncSession = Depends(get_db),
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
    return _issue_tokens(user)


@router.get("/me", response_model=UserOut)
async def me(
    current: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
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
    db: AsyncSession = Depends(get_db),
) -> ApiKeyCreateResponse:
    """Create a CI/CD API key. The plaintext key is returned exactly once."""
    if current.via_api_key:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "API keys cannot mint API keys")
    if body.project_id:
        await get_owned_project(body.project_id, current, db)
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
    db: AsyncSession = Depends(get_db),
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
    db: AsyncSession = Depends(get_db),
) -> None:
    """Revoke one of the caller's API keys (404 if not theirs)."""
    if current.via_api_key:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "API keys cannot manage API keys")
    key = await db.get(ApiKey, key_id)
    if key is None or key.user_id != current.user_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "API key not found")
    await db.delete(key)
