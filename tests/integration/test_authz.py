"""Authorization matrix: ownership isolation, API keys, refresh rotation, roles, rate limit."""

from __future__ import annotations

import pytest

from axiom.core.security import create_access_token, create_refresh_token
from tests.conftest import sql


class _Stub:
    def generate(self, code, **kw):
        from types import SimpleNamespace

        return [
            SimpleNamespace(
                pattern="sql_injection",
                original="x",
                patched="y",
                confidence=0.9,
                verified=True,
                test_results={},
                line=2,
                diff="--- a\n+++ b\n",
                description="d",
                file_path=kw.get("file_path"),
            )
        ]


@pytest.fixture
def world(client, make_user, make_project, monkeypatch):
    """User A owns a project with one patch and a graph; user B is a stranger."""
    from axiom.api import patches

    monkeypatch.setattr(patches, "get_patch_generator", lambda: _Stub())
    a_id, a = make_user(name="alice")
    b_id, b = make_user(name="bob")
    pid = make_project(a)
    patch_id = client.post(
        f"/api/v1/patches/{pid}/generate", json={"file_path": "app.py"}, headers=a
    ).json()[0]["patch_id"]
    return {"a": a, "b": b, "a_id": a_id, "b_id": b_id, "pid": pid, "patch": patch_id}


def _routes(w):
    pid, patch = w["pid"], w["patch"]
    return [
        ("GET", f"/api/v1/projects/{pid}", None),
        ("DELETE", f"/api/v1/projects/{pid}", None),
        ("GET", f"/api/v1/graph/{pid}", None),
        ("GET", f"/api/v1/graph/{pid}/health", None),
        ("GET", f"/api/v1/graph/{pid}/function/f1", None),
        ("GET", f"/api/v1/patches/{pid}", None),
        ("GET", f"/api/v1/patches/{pid}/{patch}", None),
        ("POST", f"/api/v1/patches/{pid}/{patch}/accept", None),
        ("POST", f"/api/v1/patches/{pid}/{patch}/reject", None),
        ("POST", f"/api/v1/patches/{pid}/generate", {"file_path": "app.py"}),
        ("POST", f"/api/v1/analyze/workspace?project_id={pid}", None),
        ("POST", "/api/v1/analyze/file", {"project_id": pid, "file_path": "app.py"}),
        ("POST", "/api/v1/analyze/function", {"project_id": pid, "function_id": "f1"}),
    ]


def test_foreign_user_gets_404_everywhere(client, world):
    for method, url, body in _routes(world):
        r = client.request(method, url, json=body, headers=world["b"])
        assert r.status_code == 404, (method, url, r.status_code)
    # Nothing was destroyed or mutated by the attempts.
    assert client.get(f"/api/v1/projects/{world['pid']}", headers=world["a"]).status_code == 200
    got = client.get(f"/api/v1/patches/{world['pid']}/{world['patch']}", headers=world["a"])
    assert got.json()["status"] == "pending"


def test_anonymous_gets_401_everywhere(client, world):
    for method, url, body in _routes(world):
        assert client.request(method, url, json=body).status_code == 401, url


def test_patch_id_scoped_to_project(client, world, make_project, project_dir):
    other = make_project(world["a"], project_dir.parent)
    url = f"/api/v1/patches/{other}/{world['patch']}"
    assert client.get(url, headers=world["a"]).status_code == 404
    assert client.post(url + "/accept", headers=world["a"]).status_code == 404


def test_patch_accept_reject(client, world):
    base = f"/api/v1/patches/{world['pid']}/{world['patch']}"
    assert client.post(base + "/accept", headers=world["a"]).json()["status"] == "accepted"
    assert client.post(base + "/reject", headers=world["a"]).json()["status"] == "rejected"


def test_project_listing_scoped_and_admin_all(client, world, make_user, make_project, tmp_path):
    root = tmp_path / "bobs"
    root.mkdir()
    bob_pid = make_project(world["b"], root)
    assert [p["id"] for p in client.get("/api/v1/projects", headers=world["a"]).json()] == [
        world["pid"]
    ]
    assert [p["id"] for p in client.get("/api/v1/projects", headers=world["b"]).json()] == [bob_pid]
    assert client.get("/api/v1/projects?all=true", headers=world["a"]).status_code == 403
    _, admin = make_user("admin")
    ids = {p["id"] for p in client.get("/api/v1/projects?all=true", headers=admin).json()}
    assert ids == {world["pid"], bob_pid}
    assert client.get(f"/api/v1/projects/{world['pid']}", headers=admin).status_code == 200


def test_api_key_roundtrip(client, world):
    created = client.post("/api/v1/auth/apikeys", json={"name": "ci"}, headers=world["a"])
    key = created.json()["api_key"]
    assert key.startswith("axk_")
    for hdr in ({"Authorization": f"Bearer {key}"}, {"X-API-Key": key}):
        r = client.get("/api/v1/auth/me", headers=hdr)
        assert r.status_code == 200 and r.json()["username"] == "alice"
    assert sql("SELECT last_used FROM api_keys")[0][0] is not None
    assert (
        client.get(f"/api/v1/projects/{world['pid']}", headers={"X-API-Key": key}).status_code
        == 200
    )
    # Revoked key stops working.
    sql("DELETE FROM api_keys")
    assert client.get("/api/v1/auth/me", headers={"X-API-Key": key}).status_code == 401
    assert client.get("/api/v1/auth/me", headers={"X-API-Key": "axk_unknown"}).status_code == 401


def test_project_scoped_key(client, world, make_project, tmp_path):
    second_root = tmp_path / "second"
    second_root.mkdir()
    second = make_project(world["a"], second_root)
    key = client.post(
        "/api/v1/auth/apikeys",
        json={"name": "scoped", "project_id": world["pid"]},
        headers=world["a"],
    ).json()["api_key"]
    hdr = {"X-API-Key": key}
    assert client.get(f"/api/v1/projects/{world['pid']}", headers=hdr).status_code == 200
    assert client.get(f"/api/v1/projects/{second}", headers=hdr).status_code == 404
    assert [p["id"] for p in client.get("/api/v1/projects", headers=hdr).json()] == [world["pid"]]
    assert (
        client.post(
            "/api/v1/projects", json={"name": "n", "root_path": str(tmp_path)}, headers=hdr
        ).status_code
        == 403
    )
    assert client.post("/api/v1/auth/apikeys", json={"name": "k"}, headers=hdr).status_code == 403


def test_api_key_for_foreign_project_rejected(client, world):
    r = client.post(
        "/api/v1/auth/apikeys", json={"name": "x", "project_id": world["pid"]}, headers=world["b"]
    )
    assert r.status_code == 404


def test_refresh_rotation_via_body(client, world):
    sub = f"user:{world['a_id']}"
    refresh = create_refresh_token(sub)
    r = client.post("/api/v1/auth/refresh", json={"refresh_token": refresh})
    assert r.status_code == 200
    new = r.json()
    assert new["refresh_token"] != refresh
    me = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {new['access_token']}"})
    assert me.json()["id"] == world["a_id"]
    # New refresh token works too; query-string tokens are no longer accepted.
    assert (
        client.post(
            "/api/v1/auth/refresh", json={"refresh_token": new["refresh_token"]}
        ).status_code
        == 200
    )
    assert client.post(f"/api/v1/auth/refresh?refresh_token={refresh}").status_code == 422


def test_token_type_confusion_rejected(client, world):
    sub = f"user:{world['a_id']}"
    access, _ = create_access_token(sub)
    assert client.post("/api/v1/auth/refresh", json={"refresh_token": access}).status_code == 401
    bearer = {"Authorization": f"Bearer {create_refresh_token(sub)}"}
    assert client.get("/api/v1/projects", headers=bearer).status_code == 401


def test_local_login_rate_limited(client):
    codes = [
        client.post("/api/v1/auth/local", json={"email": "a@b.c", "password": "x"}).status_code
        for _ in range(12)
    ]
    assert codes[:10] == [401] * 10 and codes[10:] == [429, 429]


def test_login_limit_is_per_email_not_per_ip(client):
    """One locked-out email must not block other users behind the same IP; case is normalized."""
    for _ in range(10):
        client.post("/api/v1/auth/local", json={"email": "Victim@B.c", "password": "x"})
    assert (
        client.post("/api/v1/auth/local", json={"email": "victim@b.c", "password": "x"}).status_code
        == 429
    )
    assert (
        client.post("/api/v1/auth/local", json={"email": "other@b.c", "password": "x"}).status_code
        == 401
    )


def test_login_verifies_password_even_for_unknown_email(client, monkeypatch):
    """Unknown emails still run one bcrypt check (against a dummy hash) for timing parity."""
    import axiom.api.auth as auth_mod

    calls: list[str] = []
    real = auth_mod.verify_password

    def spy(plain: str, hashed: str) -> bool:
        calls.append(hashed)
        return real(plain, hashed)

    monkeypatch.setattr(auth_mod, "verify_password", spy)
    r = client.post("/api/v1/auth/local", json={"email": "nobody@b.c", "password": "x"})
    assert r.status_code == 401 and calls == [auth_mod._DUMMY_HASH]


def test_login_limit_is_shared_and_expires(client):
    """Attempts live in the DB (every replica sees them); attempts older than the window expire."""
    from datetime import UTC, datetime, timedelta

    from tests.conftest import PG_URL

    old = datetime.now(UTC) - timedelta(minutes=5)
    for _ in range(10):  # another replica's attempts, long ago
        sql(
            "INSERT INTO login_attempts (ip, email, at) VALUES (?, ?, ?)",
            "testclient",
            "a@b.c",
            old if PG_URL else old.strftime("%Y-%m-%d %H:%M:%S.%f"),
        )
    body = {"email": "a@b.c", "password": "x"}
    assert client.post("/api/v1/auth/local", json=body).status_code == 401  # expired: not counted
    assert sql("SELECT COUNT(*) FROM login_attempts")[0][0] == 1  # old rows pruned
    for _ in range(9):
        client.post("/api/v1/auth/local", json=body)
    assert client.post("/api/v1/auth/local", json=body).status_code == 429


def test_oauth_state(client, set_env):
    set_env(GITHUB_CLIENT_ID="cid", AXIOM_AUTH_PROVIDER="github")
    r = client.get("/api/v1/auth/login", follow_redirects=False)
    assert r.status_code == 307
    loc = r.headers["location"]
    assert "state=" in loc and "redirect_uri=http%3A%2F%2F" in loc
    assert client.get("/api/v1/auth/callback?code=c&state=forged").status_code == 400
    assert client.get("/api/v1/auth/callback?code=c").status_code == 422


def test_refresh_single_use(client, world):
    tok = create_refresh_token(f"user:{world['a_id']}")
    assert client.post("/api/v1/auth/refresh", json={"refresh_token": tok}).status_code == 200
    assert client.post("/api/v1/auth/refresh", json={"refresh_token": tok}).status_code == 401


def test_list_and_revoke_api_keys(client, world):
    k = client.post("/api/v1/auth/apikeys", json={"name": "ci"}, headers=world["a"]).json()
    listed = client.get("/api/v1/auth/apikeys", headers=world["a"]).json()
    assert [x["id"] for x in listed] == [k["id"]] and "api_key" not in listed[0]
    assert client.get("/api/v1/auth/apikeys", headers=world["b"]).json() == []
    url = f"/api/v1/auth/apikeys/{k['id']}"
    assert client.delete(url, headers=world["b"]).status_code == 404
    # any key principal (even unscoped) cannot mint keys
    assert (
        client.post(
            "/api/v1/auth/apikeys", json={"name": "x"}, headers={"X-API-Key": k["api_key"]}
        ).status_code
        == 403
    )
    assert client.delete(url, headers=world["a"]).status_code == 204
    assert client.get("/api/v1/auth/me", headers={"X-API-Key": k["api_key"]}).status_code == 401


def _gh(monkeypatch, user: dict, orgs=()):
    from types import SimpleNamespace

    import httpx

    class FakeClient:
        def __init__(self, *a, **k): ...
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return None

        async def post(self, url, **k):
            return SimpleNamespace(json=lambda: {"access_token": "gh"})

        async def get(self, url, **k):
            return SimpleNamespace(
                json=lambda: [{"login": o} for o in orgs] if url.endswith("orgs") else user
            )

    from axiom.api import auth

    monkeypatch.setattr(auth.httpx, "AsyncClient", FakeClient)
    assert httpx


def _oauth(client):
    loc = client.get("/api/v1/auth/login", follow_redirects=False).headers["location"]
    from urllib.parse import parse_qs, urlparse

    return parse_qs(urlparse(loc).query)["state"][0]


def test_oauth_callback_cookie_redirect_and_signup_gate(client, set_env, monkeypatch):
    set_env(GITHUB_CLIENT_ID="cid", AXIOM_FRONTEND_URL="http://localhost:3000")
    _gh(monkeypatch, {"id": 7, "login": "octo", "email": "o@x.io"})
    state = _oauth(client)
    r = client.get(f"/api/v1/auth/callback?code=c&state={state}", follow_redirects=False)
    assert r.status_code == 307 and "/#token=" in r.headers["location"]
    # state without the browser cookie is rejected
    client.cookies.clear()
    assert client.get(f"/api/v1/auth/callback?code=c&state={state}").status_code == 400


def test_oauth_signup_closed_on_public_bind_and_allowlist(set_env, monkeypatch, worker):
    from fastapi.testclient import TestClient

    from axiom.main import app

    set_env(
        GITHUB_CLIENT_ID="cid",
        AXIOM_AUTH_REQUIRED="true",
    )
    _gh(monkeypatch, {"id": 8, "login": "stranger", "email": "s@x.io"})
    with TestClient(
        app, base_url="http://10.0.0.5", headers={"host": "localhost"}
    ) as c:  # real listen addr is public
        assert c.get(f"/api/v1/auth/callback?code=c&state={_oauth(c)}").status_code == 403
        set_env(AXIOM_GITHUB_ALLOWED_USERS="stranger")
        r = c.get(f"/api/v1/auth/callback?code=c&state={_oauth(c)}", follow_redirects=False)
        assert r.status_code == 307 and "refresh_token" not in r.headers["location"]


def test_probe_paths_skip_host_check(client):
    assert client.get("/health", headers={"host": "10.0.0.5"}).status_code == 200
    assert client.get("/ready", headers={"host": "10.0.0.5"}).status_code in {200, 503}
    assert client.get("/metrics", headers={"host": "10.0.0.5"}).status_code == 400


def test_api_key_cannot_manage_keys(client, world):
    k = client.post("/api/v1/auth/apikeys", json={"name": "ci"}, headers=world["a"]).json()
    hdr = {"X-API-Key": k["api_key"]}
    assert client.get("/api/v1/auth/apikeys", headers=hdr).status_code == 403
    assert client.delete(f"/api/v1/auth/apikeys/{k['id']}", headers=hdr).status_code == 403


def test_oauth_org_lookup_error_is_502(client, set_env, monkeypatch):
    from types import SimpleNamespace

    set_env(GITHUB_CLIENT_ID="cid", AXIOM_GITHUB_ALLOWED_ORGS="acme")
    _gh(monkeypatch, {"id": 11, "login": "z", "email": "z@x.io"})
    from axiom.api import auth

    inner = auth.httpx.AsyncClient

    class Bad(inner):  # type: ignore[valid-type, misc]
        async def get(self, url, **k):
            if url.endswith("orgs"):
                return SimpleNamespace(status_code=403, json=lambda: {"message": "no"})
            return await super().get(url, **k)

    monkeypatch.setattr(auth.httpx, "AsyncClient", Bad)
    assert client.get(f"/api/v1/auth/callback?code=c&state={_oauth(client)}").status_code == 502


def test_oauth_email_link_and_conflict(client, set_env, monkeypatch, make_user):
    set_env(GITHUB_CLIENT_ID="cid")
    uid, _ = make_user(name="linkme")
    _gh(monkeypatch, {"id": 9, "login": "x", "email": "linkme@axiom.test"})
    r = client.get(f"/api/v1/auth/callback?code=c&state={_oauth(client)}", follow_redirects=False)
    assert r.status_code == 307 and sql("SELECT github_id FROM users WHERE id=?", uid)[0][0] == "9"
    _gh(monkeypatch, {"id": 10, "login": "y", "email": "linkme@axiom.test"})
    assert client.get(f"/api/v1/auth/callback?code=c&state={_oauth(client)}").status_code == 409


def test_host_header_and_ws_origin(client, make_user, make_project):
    assert client.get("/metrics", headers={"host": "evil.example"}).status_code == 400
    _, h = make_user()
    pid = make_project(h)
    tok = h["Authorization"].split()[1]
    from starlette.websockets import WebSocketDisconnect

    with client.websocket_connect(f"/ws/{pid}", headers={"origin": "http://evil.example"}) as ws:
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()
        assert exc.value.code == 4403
    for origin in ("http://localhost:3000", "http://127.0.0.1:5173", "http://127.0.0.1:3000"):
        with client.websocket_connect(f"/ws/{pid}", headers={"origin": origin}) as ws:
            ws.send_json({"type": "auth", "token": tok})
            assert ws.receive_json()["type"] == "ready"


def test_analyze_file_accepts_deleted_file(client, world, project_dir, worker):
    r = client.post(
        "/api/v1/analyze/file",
        json={"project_id": world["pid"], "file_path": "gone.py"},
        headers=world["a"],
    )
    assert r.status_code == 200
    assert (
        client.post(
            "/api/v1/analyze/file",
            json={"project_id": world["pid"], "file_path": "../gone.py"},
            headers=world["a"],
        ).status_code
        == 400
    )
