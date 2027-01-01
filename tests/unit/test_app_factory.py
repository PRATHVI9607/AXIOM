"""`create_app(settings)`: the whole application follows the settings it is given."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from axiom.core.config import Settings
from axiom.main import create_app


def _client(**env):
    return TestClient(create_app(Settings(_env_file=None, **env)), base_url="http://127.0.0.1")


@pytest.mark.parametrize(
    ("host", "status"),
    [("axiom.example.com", 200), ("127.0.0.1", 200), ("evil.example", 400), ("localhost", 400)],
)
def test_only_configured_hosts_are_served(host, status):
    c = _client(AXIOM_ALLOWED_HOSTS="127.0.0.1", AXIOM_BASE_URL="https://axiom.example.com")
    assert c.get("/", headers={"host": host}).status_code == status


@pytest.mark.parametrize(
    ("origin", "allowed"),
    [("https://ui.example.com", True), ("https://evil.example", False), ("null", False)],
)
def test_only_the_configured_frontend_may_read_responses(origin, allowed):
    c = _client(AXIOM_FRONTEND_URL="https://ui.example.com", AXIOM_ALLOWED_HOSTS="127.0.0.1")
    headers = {"Origin": origin, "Access-Control-Request-Method": "POST"}
    for r in (c.get("/", headers=headers), c.options("/api/v1/projects", headers=headers)):
        assert r.headers.get("access-control-allow-origin") == (origin if allowed else None)
        assert "access-control-allow-credentials" not in r.headers


def test_two_apps_do_not_share_settings():
    a, b = _client(AXIOM_ALLOWED_HOSTS="a.example"), _client(AXIOM_ALLOWED_HOSTS="b.example")
    assert a.get("/", headers={"host": "a.example"}).status_code == 200
    assert b.get("/", headers={"host": "a.example"}).status_code == 400


SECRET = "the-secret-of-this-app-only-0123456789"


@pytest.fixture
def own(tmp_path, set_env):
    """Settings that differ from the environment's in everything that protects a server."""
    from axiom.cli import run_migrations
    from axiom.core.config import process_settings

    set_env(AXIOM_AUTH_REQUIRED="false", AXIOM_ALLOWED_ROOTS="")

    def make(**env):
        (tmp_path / "allowed").mkdir(exist_ok=True)
        settings = Settings(
            _env_file=None,
            **{
                "AXIOM_AUTH_REQUIRED": True,
                "AXIOM_ALLOWED_ROOTS": str(tmp_path / "allowed"),
                "AXIOM_JWT_DEV_SECRET": SECRET,
                "AXIOM_FRONTEND_URL": "https://ui.example.com",
                "DATABASE_URL": f"sqlite+aiosqlite:///{tmp_path}/own.db",
                **env,
            },
        )
        with process_settings(settings):
            run_migrations()
        return settings

    return make


def _serve(settings):
    return TestClient(create_app(settings), base_url="http://127.0.0.1")


def _add_user(path):
    import sqlite3

    con = sqlite3.connect(path)
    with con:
        con.execute(
            "INSERT INTO users (id, username, email, role, created_at)"
            " VALUES ('u', 'u', 'u@x.io', 'developer', '2027-01-01')"
        )
    con.close()


def _bearer(secret):
    from axiom.core.security import create_access_token

    token, _ = create_access_token(
        "user:u", settings=Settings(_env_file=None, AXIOM_JWT_DEV_SECRET=secret)
    )
    return {"Authorization": f"Bearer {token}"}


def test_auth_database_and_roots_are_the_apps_own(own, tmp_path):
    settings = own()
    _add_user(tmp_path / "own.db")
    with _serve(settings) as c:
        assert c.get("/api/v1/projects").status_code == 401
        assert c.get("/api/v1/projects", headers=_bearer("x" * 40)).status_code == 401
        headers = _bearer(SECRET)
        assert c.get("/api/v1/projects", headers=headers).json() == []
        (tmp_path / "elsewhere").mkdir()
        for folder, status in (("elsewhere", 400), ("allowed", 201)):
            body = {"name": folder, "root_path": str(tmp_path / folder), "languages": []}
            r = c.post("/api/v1/projects", json=body, headers=headers)
            assert r.status_code == status, r.text
        # a root the settings stop allowing later
        settings.allowed_roots = str(tmp_path / "elsewhere")
        r = c.get(f"/api/v1/projects/{r.json()['id']}", headers=headers)
        assert r.status_code == 403


def test_tokens_are_signed_with_the_apps_own_key(own, tmp_path):
    import jwt

    from axiom.core.security import hash_password

    settings = own()
    _add_user(tmp_path / "own.db")
    import sqlite3

    con = sqlite3.connect(tmp_path / "own.db")
    with con:
        con.execute("UPDATE users SET password_hash=?", (hash_password("correct horse staple"),))
    con.close()
    with _serve(settings) as c:
        body = {"email": "u@x.io", "password": "correct horse staple"}
        tokens = c.post("/api/v1/auth/local", json=body).json()
        for kind in ("access_token", "refresh_token"):
            assert jwt.decode(tokens[kind], SECRET, algorithms=["HS256"])["sub"] == "user:u"
        r = c.post("/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
        assert jwt.decode(r.json()["access_token"], SECRET, algorithms=["HS256"])


@pytest.mark.parametrize(
    ("origin", "secret", "code"),
    [
        ("https://evil.example", SECRET, 4403),
        ("https://ui.example.com", "x" * 40, 4401),
        ("https://ui.example.com", SECRET, 4404),  # let in; there is no such project
    ],
)
def test_the_websocket_checks_the_apps_own_origin_and_key(own, tmp_path, origin, secret, code):
    from starlette.websockets import WebSocketDisconnect

    settings = own()
    _add_user(tmp_path / "own.db")
    token = _bearer(secret)["Authorization"].split()[1]
    with (
        _serve(settings) as c,
        pytest.raises(WebSocketDisconnect) as closed,
        c.websocket_connect("/ws/none", headers={"origin": origin}) as ws,
    ):
        ws.send_json({"type": "auth", "token": token})
        ws.receive_json()
    assert closed.value.code == code


def test_startup_and_the_bind_guard_judge_the_apps_own_settings(own):
    unsafe = _serve(own(AXIOM_ALLOWED_ROOTS="", AXIOM_ALLOW_INSECURE=False))
    with pytest.raises(RuntimeError, match="AXIOM_ALLOWED_ROOTS"), unsafe:
        pass
    public = TestClient(create_app(own(AXIOM_ALLOW_INSECURE=False)), base_url="http://192.0.2.1")
    assert public.get("/", headers={"host": "127.0.0.1"}).status_code == 503


def test_services_follow_the_running_app_and_then_the_environment_again(own):
    from axiom.core import database
    from axiom.core.config import get_settings
    from axiom.services.embed_service import get_embedder

    outside, url = get_embedder(), database.bound_url
    settings = own(AXIOM_OLLAMA_MODEL="other-model")
    with _serve(settings):
        assert get_settings() is settings and get_embedder().settings is settings
        assert database.bound_url == settings.database_url
    assert get_settings() is not settings and get_embedder() is outside
    assert database.bound_url == url


def test_two_configurations_cannot_run_in_one_process(own):
    with _serve(own()), pytest.raises(RuntimeError, match="already running"), _serve(None):
        pass


def test_an_app_that_was_not_started_does_not_use_another_database(own):
    with pytest.raises(RuntimeError, match="lifespan"):
        _serve(own()).post("/api/v1/auth/local", json={"email": "u@x.io", "password": "x"})
