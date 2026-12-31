"""Ownership of project roots: one user cannot register another user's directory."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi import HTTPException
from starlette.websockets import WebSocketDisconnect

from axiom.api import deps
from axiom.api.projects import create_project
from axiom.core.config import Settings, get_settings
from axiom.core.database import AsyncSessionLocal
from axiom.core.security import CurrentUser
from axiom.models.api_models import ProjectCreateRequest
from axiom.models.db_models import User
from tests.conftest import sql


def _post(client, headers, root: Path | str):
    body = {"name": "p", "root_path": str(root)}
    return client.post("/api/v1/projects", json=body, headers=headers)


@pytest.fixture()
def tree(tmp_path):
    repo = tmp_path / "shared" / "repo"
    (repo / "sub").mkdir(parents=True)
    return repo


@pytest.mark.parametrize("target", ["repo", "repo/sub", ".", "link"])
def test_other_owner_overlapping_root_409(client, make_user, tree, target):
    _, alice = make_user(name="alice")
    _, bob = make_user(name="bob")
    assert _post(client, alice, tree).status_code == 201
    shared = tree.parent
    (shared / "link").symlink_to(tree)
    r = _post(client, bob, shared / target)
    assert r.status_code == 409 and "another user" in r.json()["detail"]
    assert str(tree) not in r.json()["detail"]
    assert client.get("/api/v1/projects", headers=bob).json() == []  # nothing was stored


def test_same_owner_and_sibling_roots_ok(client, make_user, tree):
    _, alice = make_user(name="alice")
    _, bob = make_user(name="bob")
    for root in (tree, tree, tree / "sub", tree.parent):
        assert _post(client, alice, root).status_code == 201
    # a name prefix is not containment (checked in a tree alice's parent root does not cover)
    other = tree.parent.parent / "shared-2"
    other.mkdir()
    assert _post(client, bob, other).status_code == 201


def test_ownerless_project_root_is_protected(client, make_user, tree):
    _, alice = make_user(name="alice")
    _, bob = make_user(name="bob")
    assert _post(client, alice, tree).status_code == 201
    sql("UPDATE projects SET owner_id = NULL")
    assert _post(client, bob, tree).status_code == 409


def test_create_auth_failure_and_bad_input(client, make_user, tree):
    _, alice = make_user(name="alice")
    assert _post(client, {}, tree).status_code == 401
    assert _post(client, alice, "relative/dir").status_code == 400
    assert _post(client, alice, tree / "missing").status_code == 400


def test_single_user_mode_is_unrestricted(client, make_user, tree, set_env):
    _, alice = make_user(name="alice")
    assert _post(client, alice, tree).status_code == 201
    set_env(AXIOM_AUTH_REQUIRED="false")
    assert _post(client, {}, tree).status_code == 201


@pytest.fixture()
def two_users(client, make_user):
    """Two user ids, inserted outside the async test (the SQL helper runs its own loop)."""
    return [make_user(name=n)[0] for n in ("alice", "bob")]


async def test_concurrent_registration_has_one_winner(two_users, tree):
    first, second = two_users

    async def _create(db, user_id: str) -> None:
        current = CurrentUser(await db.get_one(User, user_id))
        body = ProjectCreateRequest(name="p", root_path=str(tree))
        await create_project(body, current=current, db=db, settings=get_settings())

    async def _second() -> int:
        async with AsyncSessionLocal() as db:
            try:
                await _create(db, second)
            except HTTPException as exc:
                await db.rollback()
                return exc.status_code
            await db.commit()
            return 201

    async with AsyncSessionLocal() as db:
        await _create(db, first)  # checked and inserted, deliberately not yet committed
        rival = asyncio.create_task(_second())
        # A correct rival blocks on our lock until we commit; a racy one finishes now with 201.
        await asyncio.wait([rival], timeout=1)
        await db.commit()
    assert await rival == 409


def test_user_placeholder_is_the_user_id(client, make_user, tmp_path, set_env):
    """Two accounts with one username get disjoint roots and cannot reach each other."""
    repos = tmp_path / "repos"
    (first_id, first), (second_id, second) = (make_user(name=n) for n in ("sam", "tmp"))
    sql("UPDATE users SET username = ? WHERE id = ?", "sam", second_id)
    for uid in (first_id, second_id):
        (repos / uid / "app").mkdir(parents=True)
    (repos / "sam").mkdir()
    set_env(AXIOM_ALLOWED_ROOTS=str(repos / "{user}"))

    r = _post(client, first, repos / first_id / "app")
    assert r.status_code == 201
    pid = r.json()["id"]
    for bad in (
        repos / second_id / "app",  # squatting on the namesake's directory
        repos / "sam",  # usernames name nothing
        repos,
        repos / first_id / ".." / second_id,
    ):
        assert _post(client, first, bad).status_code == 400, bad
    assert client.get(f"/api/v1/projects/{pid}", headers=second).status_code == 404
    assert client.get("/api/v1/projects", headers=second).json() == []
    assert client.get("/api/v1/fs/dirs", headers=second).json()["path"] == str(repos / second_id)
    r = client.get("/api/v1/fs/dirs", headers=second, params={"path": str(repos / first_id)})
    assert r.status_code == 403


def test_folder_picker_opens_first_existing_root(client, make_user, tmp_path, set_env):
    (tmp_path / "shared").mkdir()
    set_env(AXIOM_ALLOWED_ROOTS=f"{tmp_path / 'repos' / '{user}'},{tmp_path / 'shared'}")
    _, alice = make_user(name="alice")
    r = client.get("/api/v1/fs/dirs", headers=alice)
    assert r.status_code == 200 and r.json()["path"] == str(tmp_path / "shared")


def test_root_is_revalidated_on_access(client, make_user, tree, set_env):
    """A project registered before `{user}` was configured stops being readable."""
    _, alice = make_user(name="alice")
    pid = _post(client, alice, tree).json()["id"]
    urls = [f"/api/v1/projects/{pid}", f"/api/v1/graph/{pid}", f"/api/v1/insights/{pid}"]
    assert client.get(urls[0], headers=alice).status_code == 200
    set_env(AXIOM_ALLOWED_ROOTS=str(tree.parent / "{user}"))
    for url in urls:
        r = client.get(url, headers=alice)
        assert r.status_code == 403 and "allowed roots" in r.json()["detail"], url
    _, admin = make_user(role="admin")  # judged by the owner's roots, not the caller's
    assert client.get(urls[0], headers=admin).status_code == 403
    _, bob = make_user(name="bob")
    assert client.get(urls[0], headers=bob).status_code == 404  # existence stays hidden
    assert client.delete(urls[0], headers=alice).status_code == 204  # can still be removed


def test_ownerless_project_has_no_user_root(client, make_user, tree, set_env):
    uid, alice = make_user(name="alice")
    pid = _post(client, alice, tree).json()["id"]
    sql("UPDATE projects SET owner_id = NULL")
    set_env(AXIOM_ALLOWED_ROOTS=str(tree.parent / "{user}"))
    _, admin = make_user(role="admin")
    assert client.get(f"/api/v1/projects/{pid}", headers=admin).status_code == 403


def test_case_insensitive_filesystem_overlap(client, make_user, tmp_path, monkeypatch):
    for name in ("Repo", "REPO"):
        (tmp_path / name).mkdir(exist_ok=True)
    monkeypatch.setattr(deps, "_case_insensitive", lambda path: True)
    _, alice = make_user(name="alice")
    _, bob = make_user(name="bob")
    assert _post(client, alice, tmp_path / "Repo").status_code == 201
    assert _post(client, bob, tmp_path / "REPO").status_code == 409


def test_case_insensitivity_is_probed_per_path(tmp_path, monkeypatch):
    for name in ("Repo", "rEPO"):
        (tmp_path / name).mkdir(exist_ok=True)
    assert deps._case_insensitive(tmp_path / "Repo") is False
    monkeypatch.setattr(deps.os.path, "samefile", lambda a, b: True)
    assert deps._case_insensitive(tmp_path / "Repo" / "gone") is True


def test_websocket_says_the_root_is_disallowed(client, make_user, tree, set_env):
    _, alice = make_user(name="alice")
    pid = _post(client, alice, tree).json()["id"]
    set_env(AXIOM_ALLOWED_ROOTS=str(tree.parent / "{user}"))
    with client.websocket_connect(f"/ws/{pid}") as ws:
        ws.send_json({"type": "auth", "token": alice["Authorization"].split()[1]})
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
    assert closed.value.code == 4430  # not 4401: the sign-in is fine


def test_root_resolution_stays_off_the_event_loop(client, make_user, tree, set_env, monkeypatch):
    on_loop: list[bool] = []
    real = Settings.allowed_roots_for

    def spy(self, user_id):
        on_loop.append(asyncio._get_running_loop() is not None)
        return real(self, user_id)

    monkeypatch.setattr(Settings, "allowed_roots_for", spy)
    set_env(AXIOM_ALLOWED_ROOTS=str(tree.parent))
    _, alice = make_user(name="alice")
    pid = _post(client, alice, tree).json()["id"]
    assert client.get("/api/v1/fs/dirs", headers=alice).status_code == 200
    assert client.get(f"/api/v1/projects/{pid}", headers=alice).status_code == 200
    assert len(on_loop) == 3 and not any(on_loop)
