"""Login, sign-up and startup rules of a server that other people can reach."""

from __future__ import annotations

import multiprocessing
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from axiom.core.security import hash_password, validate_startup
from tests.conftest import sql

CALLBACK = "/api/v1/auth/callback?code=c&state="
PASSWORD = "correct horse battery"


@pytest.fixture
def github(monkeypatch):
    """Fake GitHub: `github(user, emails)`; `emails` None = the address endpoint refuses."""
    from axiom.api import auth

    def _install(user, emails=(), orgs=()):
        class FakeClient:
            def __init__(self, *a, **k): ...
            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return None

            async def post(self, url, **k):
                return SimpleNamespace(status_code=200, json=lambda: {"access_token": "gh"})

            async def get(self, url, **k):
                if url.endswith("/user/emails"):
                    if emails is None:
                        return SimpleNamespace(status_code=404, json=lambda: {"message": "no"})
                    return SimpleNamespace(status_code=200, json=lambda: list(emails))
                if url.endswith("/user/orgs"):
                    return SimpleNamespace(
                        status_code=200, json=lambda: [{"login": o} for o in orgs]
                    )
                assert url.endswith("/user")
                return SimpleNamespace(status_code=200, json=lambda: user)

        monkeypatch.setattr(auth.httpx, "AsyncClient", FakeClient)

    return _install


def _mail(email, primary=True, verified=True):
    return {"email": email, "primary": primary, "verified": verified}


def _sign_in(client):
    from urllib.parse import parse_qs, urlparse

    loc = client.get("/api/v1/auth/login", follow_redirects=False).headers["location"]
    state = parse_qs(urlparse(loc).query)["state"][0]
    return client.get(CALLBACK + state, follow_redirects=False)


def _gh_id(uid):
    return sql("SELECT github_id FROM users WHERE id=?", uid)[0][0]


@pytest.mark.parametrize(
    "emails",
    [
        [_mail("victim@axiom.test", verified=False)],
        [_mail("victim@axiom.test", primary=False)],
        [],
        None,
        [_mail("other@axiom.test")],
        [{"email": None, "primary": True, "verified": True}, "junk"],
    ],
)
@pytest.mark.parametrize("open_signup", ["true", "false"])
def test_unverified_email_never_takes_over_an_account(
    client, set_env, github, make_user, emails, open_signup
):
    set_env(GITHUB_CLIENT_ID="cid", AXIOM_OPEN_SIGNUP=open_signup)
    uid, _ = make_user("admin", name="victim")
    github({"id": 66, "login": "mallory", "email": "victim@axiom.test"}, emails)
    r = _sign_in(client)
    assert _gh_id(uid) is None
    assert r.status_code == (307 if open_signup == "true" else 403)
    if open_signup == "true":  # a separate account, without the claimed address
        role, email = sql("SELECT role, email FROM users WHERE github_id='66'")[0]
        assert role == "developer" and email != "victim@axiom.test"


def test_verified_primary_email_links_the_invited_account(client, set_env, github, make_user):
    """An admin-created user can sign in with GitHub although sign-up is closed."""
    set_env(GITHUB_CLIENT_ID="cid")
    uid, _ = make_user(name="linkme")
    github({"id": 9, "login": "x", "email": None}, [_mail("LinkMe@Axiom.test")])
    assert _sign_in(client).status_code == 307 and _gh_id(uid) == "9"
    # already linked: a second GitHub account with that address does not replace the first
    github({"id": 10, "login": "y", "email": None}, [_mail("linkme@axiom.test")])
    assert _sign_in(client).status_code == 409 and _gh_id(uid) == "9"


@pytest.mark.parametrize(
    "allowlist", [{"AXIOM_GITHUB_ALLOWED_USERS": "alice"}, {"AXIOM_GITHUB_ALLOWED_ORGS": "acme"}]
)
def test_an_invited_user_need_not_be_on_the_signup_allowlist(
    client, set_env, github, make_user, allowlist
):
    """`axiom user add` is the other way in (PRODUCTION.md); the allowlist is for sign-ups."""
    set_env(GITHUB_CLIENT_ID="cid", **allowlist)
    uid, _ = make_user(name="linkme")
    for emails in ([_mail("linkme@axiom.test", verified=False)], [_mail("bob@axiom.test")], []):
        github({"id": 9, "login": "bob"}, emails)
        assert _sign_in(client).status_code == 403 and _gh_id(uid) is None
    assert sql("SELECT COUNT(*) FROM users")[0][0] == 1
    github({"id": 9, "login": "bob"}, [_mail("linkme@axiom.test")])
    assert _sign_in(client).status_code == 307 and _gh_id(uid) == "9"


def test_signup_is_closed_behind_a_loopback_proxy(client, set_env, github):
    """`client` listens on loopback, as a server behind a TLS proxy does."""
    set_env(GITHUB_CLIENT_ID="cid")
    github({"id": 7, "login": "stranger"}, [_mail("s@x.io")])
    assert _sign_in(client).status_code == 403
    assert sql("SELECT COUNT(*) FROM users")[0][0] == 0
    set_env(AXIOM_GITHUB_ALLOWED_USERS="Stranger")
    assert _sign_in(client).status_code == 307


# ── Startup ──────────────────────────────────────────────


def _settings(monkeypatch, **env):
    from axiom.core.config import Settings

    for k in ("AXIOM_ALLOW_INSECURE", "AXIOM_JWT_DEV_SECRET", "AXIOM_ALLOWED_HOSTS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://h/db")
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    return Settings(_env_file=None)


def test_auth_on_loopback_still_needs_allowed_roots(monkeypatch):
    with pytest.raises(RuntimeError, match="AXIOM_ALLOWED_ROOTS"):
        validate_startup(_settings(monkeypatch), "127.0.0.1")
    validate_startup(_settings(monkeypatch, AXIOM_ALLOWED_ROOTS="/srv"), "127.0.0.1")


@pytest.mark.parametrize(
    "env",
    [
        {"AXIOM_BASE_URL": "https://axiom.example.com"},
        {"AXIOM_ALLOWED_HOSTS": "localhost,axiom.example.com"},
        {"AXIOM_ALLOWED_HOSTS": "*"},
    ],
)
def test_public_name_on_a_loopback_bind_needs_the_public_safeguards(monkeypatch, env):
    """Answering to a public name means a proxy fronts the loopback port."""
    s = _settings(monkeypatch, AXIOM_AUTH_REQUIRED="false", **env)
    with pytest.raises(RuntimeError, match="AUTH_REQUIRED.*RS256"):
        validate_startup(s, "127.0.0.1")


def test_local_single_user_mode_needs_nothing(monkeypatch):
    validate_startup(_settings(monkeypatch, AXIOM_AUTH_REQUIRED="false"), "127.0.0.1")


def test_several_workers_need_a_shared_key(monkeypatch):
    env = {"AXIOM_ALLOWED_ROOTS": "/srv", "WEB_CONCURRENCY": "4"}
    with pytest.raises(RuntimeError, match="AXIOM_JWT_DEV_SECRET"):
        validate_startup(_settings(monkeypatch, **env), "127.0.0.1")
    validate_startup(_settings(monkeypatch, AXIOM_JWT_DEV_SECRET="s" * 32, **env), "127.0.0.1")


def test_uvicorn_workers_flag_is_noticed(monkeypatch):
    """`uvicorn --workers N` sets no variable, but every worker is a spawned child process."""
    s = _settings(monkeypatch, AXIOM_ALLOWED_ROOTS="/srv")
    monkeypatch.setattr(multiprocessing, "parent_process", lambda: object())
    with pytest.raises(RuntimeError, match="AXIOM_JWT_DEV_SECRET"):
        validate_startup(s, "127.0.0.1")


@pytest.mark.parametrize("secret", ["", "short"])
def test_guessable_dev_secret_is_refused(monkeypatch, secret):
    s = _settings(monkeypatch, AXIOM_ALLOWED_ROOTS="/srv", AXIOM_JWT_DEV_SECRET=secret)
    with pytest.raises(RuntimeError, match="32"):
        validate_startup(s, "127.0.0.1")


# ── Email spelling ───────────────────────────────────────


async def _add_user(email):
    from axiom.core import database
    from axiom.models.db_models import User

    async with database.AsyncSessionLocal() as db:
        db.add(User(email=email, username="u", password_hash=hash_password(PASSWORD)))
        await db.commit()


def _login(client, email, password=PASSWORD):
    return client.post("/api/v1/auth/local", json={"email": email, "password": password})


@pytest.mark.parametrize("typed", ["bob@x.io", "Bob@X.io", "  BOB@x.io \t"])
def test_login_ignores_email_case_and_spaces(client, typed):
    client.portal.call(_add_user, " Bob@X.io ")
    assert sql("SELECT email FROM users")[0][0] == "bob@x.io"
    assert _login(client, typed).status_code == 200


# ── Login limits ─────────────────────────────────────────


def _failures(n, ip, email):
    now = datetime.now(UTC)
    at = now if ip_is_pg() else now.strftime("%Y-%m-%d %H:%M:%S.%f")
    for i in range(n):
        sql("INSERT INTO login_attempts (ip, email, at) VALUES (?,?,?)", ip(i), email(i), at)


def ip_is_pg():
    from tests.conftest import PG_URL

    return bool(PG_URL)


def test_one_email_from_many_addresses_is_limited(client):
    _failures(30, lambda i: f"10.0.0.{i}", lambda i: "bob@x.io")
    r = _login(client, "Bob@x.io", "no")
    assert r.status_code == 429 and int(r.headers["Retry-After"]) > 0
    assert _login(client, "eve@x.io", "no").status_code == 401


def test_password_spraying_from_one_address_is_limited(client):
    ip = "testclient"
    _failures(60, lambda i: ip, lambda i: f"u{i}@x.io")
    assert _login(client, "fresh@x.io", "no").status_code == 429


def test_successful_logins_are_not_counted(client):
    client.portal.call(_add_user, "bob@x.io")
    assert [_login(client, "bob@x.io").status_code for _ in range(12)] == [200] * 12
    assert sql("SELECT COUNT(*) FROM login_attempts")[0][0] == 0
    codes = [_login(client, "bob@x.io", "no").status_code for _ in range(11)]
    assert codes == [401] * 10 + [429]


def test_blocked_attempts_do_not_extend_the_block(client):
    for _ in range(15):
        _login(client, "bob@x.io", "no")
    assert sql("SELECT COUNT(*) FROM login_attempts")[0][0] == 10


def test_ipv6_addresses_of_one_subscriber_count_together():
    from axiom.api.auth import client_key

    def key(host):
        return client_key(SimpleNamespace(client=SimpleNamespace(host=host)))

    assert key("2001:db8:1:2::1") == key("2001:db8:1:2:ffff::9") != key("2001:db8:1:3::1")
    assert key("::ffff:192.0.2.7") == key("192.0.2.7") == "192.0.2.7"
    assert client_key(SimpleNamespace(client=None)) == "unknown"


@pytest.mark.parametrize(
    ("peer", "forwarded", "counted"),
    [
        ("127.0.0.1", "203.0.113.9", "203.0.113.9"),  # the local proxy names the client
        ("127.0.0.1", "1.1.1.1, 203.0.113.9", "203.0.113.9"),  # a forged first hop is ignored
        ("198.51.100.4", "1.1.1.1", "198.51.100.4"),  # no proxy of ours: header ignored
    ],
)
def test_proxy_header_is_trusted_only_from_the_proxy(worker, peer, forwarded, counted):
    """Through uvicorn's own proxy handling, with its default trust (127.0.0.1)."""
    from fastapi.testclient import TestClient
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

    from axiom.main import app

    with TestClient(
        ProxyHeadersMiddleware(app), client=(peer, 5), base_url="http://127.0.0.1"
    ) as c:
        c.post(
            "/api/v1/auth/local",
            json={"email": "a@x.io", "password": "no"},
            headers={"X-Forwarded-For": forwarded},
        )
    assert sql("SELECT ip FROM login_attempts") == [(counted,)]


async def test_parallel_guesses_cannot_slip_under_the_limit(worker):
    import asyncio

    import httpx

    from axiom.core import database
    from axiom.main import app

    transport = httpx.ASGITransport(app=app, client=("198.51.100.9", 1))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as c:
        body = {"email": "bob@x.io", "password": "no"}
        got = await asyncio.gather(*(c.post("/api/v1/auth/local", json=body) for _ in range(20)))
    await database.engine.dispose()
    assert sorted(r.status_code for r in got) == [401] * 10 + [429] * 10


@pytest.mark.parametrize("same", ["email", "ip"])
async def test_an_attempt_waits_for_the_one_that_is_still_uncommitted(monkeypatch, same):
    """Two attempts at one place left: the second must not count before the first is written."""
    import asyncio
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from fastapi import HTTPException
    from sqlalchemy import select

    from axiom.api import auth
    from axiom.core import database
    from axiom.models.db_models import LoginAttempt

    monkeypatch.setattr(auth, "_PAIR_LIMIT", 100)
    monkeypatch.setattr(auth, "_EMAIL_LIMIT" if same == "email" else "_IP_LIMIT", 10)

    def attempt(db, n):
        ip, email = ("10.0.0.1", f"u{n}@x.io") if same == "ip" else (f"10.0.0.{n}", "u@x.io")
        request = SimpleNamespace(client=SimpleNamespace(host=ip))
        return auth._reserve_login(request, email, db)

    async with database.AsyncSessionLocal() as first, database.AsyncSessionLocal() as second:
        now = datetime.now(UTC)
        first.add_all(LoginAttempt(ip="10.0.0.1", email="u@x.io", at=now) for _ in range(9))
        await first.commit()
        commit, reached, go = first.commit, asyncio.Event(), asyncio.Event()

        async def held():
            reached.set()
            await go.wait()
            await commit()

        monkeypatch.setattr(first, "commit", held)
        one = asyncio.create_task(attempt(first, 1))
        await reached.wait()
        two = asyncio.create_task(attempt(second, 2))
        done, _ = await asyncio.wait({two}, timeout=0.5)
        assert not done, "counted while another attempt was not yet visible"
        go.set()
        await one
        with pytest.raises(HTTPException) as refused:
            await two
        assert refused.value.status_code == 429
        await second.rollback()
        assert len((await second.scalars(select(LoginAttempt.id))).all()) == 10
    await database.engine.dispose()
