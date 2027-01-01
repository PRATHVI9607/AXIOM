"""Patch generate API: row dedup by content hash, owner-checked fetch, BOM files."""

from __future__ import annotations

import asyncio
import contextlib
import sqlite3
import threading
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import event

from axiom.api import patches as patches_api
from axiom.core import database
from axiom.services.ast_service import MAX_FILE_BYTES
from axiom.services.patch_service import PatchGenerator
from tests.conftest import DB_PATH, PG_URL

SOURCE = (
    "import hashlib\n\n\ndef a(d):\n    return hashlib.md5(d).hexdigest()\n\n\n"
    "def b(d):\n    return hashlib.md5(d).hexdigest()\n"
)


@pytest.fixture
def pid(make_project, auth_headers):
    return make_project(auth_headers)


def _generate(client: Any, headers: dict[str, str], pid: str, name: str = "w.py") -> list[dict]:
    res = client.post(f"/api/v1/patches/{pid}/generate", json={"file_path": name}, headers=headers)
    assert res.status_code == 200, res.text
    return res.json()


def test_generate_reuses_rows_for_unchanged_content(client, auth_headers, pid, project_dir):
    (project_dir / "w.py").write_text(SOURCE)
    first = _generate(client, auth_headers, pid)
    assert len({p["patch_id"] for p in first}) == 2
    client.post(f"/api/v1/patches/{pid}/{first[0]['patch_id']}/reject", headers=auth_headers)
    second = _generate(client, auth_headers, pid)
    assert [p["patch_id"] for p in second] == [p["patch_id"] for p in first]
    assert second[0]["status"] == "rejected"
    assert len(client.get(f"/api/v1/patches/{pid}", headers=auth_headers).json()) == 2

    (project_dir / "w.py").write_text(SOURCE + "\n# edited\n")
    third = _generate(client, auth_headers, pid)
    assert not {p["patch_id"] for p in third} & {p["patch_id"] for p in first}


def test_generate_and_fetch_require_auth_and_ownership(
    client, auth_headers, make_user, pid, project_dir
):
    other_headers = make_user("developer")[1]
    (project_dir / "w.py").write_text(SOURCE)
    patch_id = _generate(client, auth_headers, pid)[0]["patch_id"]
    url = f"/api/v1/patches/{pid}"
    assert client.post(f"{url}/generate", json={"file_path": "w.py"}).status_code == 401
    assert client.get(f"{url}/{patch_id}").status_code == 401
    assert client.get(f"{url}/{patch_id}", headers=auth_headers).status_code == 200
    assert client.get(f"{url}/{patch_id}", headers=other_headers).status_code == 404


def test_generate_rejects_bad_input(client, auth_headers, pid):
    url = f"/api/v1/patches/{pid}/generate"
    assert client.post(url, json={}, headers=auth_headers).status_code == 422
    assert client.post(url, json={"file_path": "../x.py"}, headers=auth_headers).status_code == 400


def test_bom_file_is_patched_and_diff_applies_to_disk_bytes(client, auth_headers, pid, project_dir):
    path: Path = project_dir / "w.py"
    one = "import hashlib\ndef a(d):\n    return hashlib.md5(d).hexdigest()\n"
    path.write_text("\ufeff" + one, encoding="utf-8")
    patches = _generate(client, auth_headers, pid)
    assert patches and all(p["verified"] for p in patches)
    old_first = path.read_text(encoding="utf-8").split("\n")[0]
    for p in patches:
        # A hunk touching line 1 must carry the BOM that is on disk.
        if "@@ -1" in p["diff"]:
            body = p["diff"].split("@@\n", 1)[1]
            removed_or_kept = [r[1:] for r in body.split("\n") if r[:1] in (" ", "-")]
            assert removed_or_kept[0] == old_first
    assert any("@@ -1" in p["diff"] for p in patches)


def test_concurrent_identical_insert_is_retried(
    client, auth_headers, pid, project_dir, monkeypatch
):
    (project_dir / "w.py").write_text(SOURCE)
    first = _generate(client, auth_headers, pid)
    client.post(f"/api/v1/patches/{pid}/{first[0]['patch_id']}/reject", headers=auth_headers)
    real = patches_api._store
    calls: list[int] = []

    async def racing(db, *args):
        calls.append(1)
        if len(calls) > 1:
            return await real(db, *args)

        async def unseen(*_a, **_k):
            return None  # as if another request had not committed its insert yet

        monkeypatch.setattr(db, "get", unseen)
        try:
            return await real(db, *args)
        finally:
            monkeypatch.delattr(db, "get")

    monkeypatch.setattr(patches_api, "_store", racing)
    second = _generate(client, auth_headers, pid)
    assert len(calls) == 2
    assert [p["patch_id"] for p in second] == [p["patch_id"] for p in first]
    assert second[0]["status"] == "rejected"


def test_generate_drops_pending_rows_of_old_content(client, auth_headers, pid, project_dir):
    (project_dir / "w.py").write_text(SOURCE)
    (project_dir / "other.py").write_text(SOURCE)
    url = f"/api/v1/patches/{pid}"
    kept = {p["patch_id"] for p in _generate(client, auth_headers, pid, "other.py")}
    accepted, pending = _generate(client, auth_headers, pid)
    client.post(f"{url}/{accepted['patch_id']}/accept", headers=auth_headers)

    (project_dir / "w.py").write_text("# moved down\n" + SOURCE)
    current = {p["patch_id"] for p in _generate(client, auth_headers, pid)}
    listed = {p["patch_id"] for p in client.get(url, headers=auth_headers).json()}
    assert listed == current | kept | {accepted["patch_id"]}
    assert client.get(f"{url}/{pending['patch_id']}", headers=auth_headers).status_code == 404

    (project_dir / "w.py").write_text("x = 1\n")  # nothing left to patch
    assert _generate(client, auth_headers, pid) == []
    listed = {p["patch_id"] for p in client.get(url, headers=auth_headers).json()}
    assert listed == kept | {accepted["patch_id"]}


def test_changed_patch_goes_back_to_pending(client, auth_headers, pid, project_dir, monkeypatch):
    (project_dir / "w.py").write_text(SOURCE)
    first = _generate(client, auth_headers, pid)[0]
    url = f"/api/v1/patches/{pid}/{first['patch_id']}"
    client.post(f"{url}/reject", headers=auth_headers)
    real = patches_api.get_patch_generator()

    class Reworded:
        def generate(self, *args, **kwargs):
            found = real.generate(*args, **kwargs)
            found[0].patched += "  # reworded"
            return found

    monkeypatch.setattr(patches_api, "get_patch_generator", Reworded)
    again = _generate(client, auth_headers, pid)[0]
    assert again["patch_id"] == first["patch_id"]
    assert again["status"] == "pending"
    assert again["created_at"] > first["created_at"]


def _crash(*_args, **_kwargs):
    raise KeyError("detector bug")


def test_generator_crash_is_a_500_and_keeps_rows(
    client, auth_headers, pid, project_dir, monkeypatch
):
    (project_dir / "w.py").write_text(SOURCE)
    before = {p["patch_id"] for p in _generate(client, auth_headers, pid)}
    monkeypatch.setattr(PatchGenerator, "_generate", _crash)
    url = f"/api/v1/patches/{pid}"
    res = client.post(f"{url}/generate", json={"file_path": "w.py"}, headers=auth_headers)
    assert res.status_code == 500
    assert "Patch generation failed" in res.json()["detail"]
    assert {p["patch_id"] for p in client.get(url, headers=auth_headers).json()} == before


@pytest.mark.skipif(bool(PG_URL), reason="deletes through a second sqlite3 connection")
@pytest.mark.parametrize("action", ["accept", "reject"])
def test_status_change_of_a_concurrently_deleted_patch_is_404(
    client, auth_headers, pid, project_dir, action
):
    (project_dir / "w.py").write_text(SOURCE)
    patch_id = _generate(client, auth_headers, pid)[0]["patch_id"]

    def delete_first(_conn, _cursor, statement, *_args):
        if statement.startswith("UPDATE patches"):  # a concurrent generate drops the row
            # `with connect()` only commits; closing() also closes (3.13 warns on a leak)
            with contextlib.closing(sqlite3.connect(DB_PATH)) as other, other:
                other.execute("DELETE FROM patches WHERE id = ?", (patch_id,))

    event.listen(database.engine.sync_engine, "before_cursor_execute", delete_first)
    try:
        res = client.post(f"/api/v1/patches/{pid}/{patch_id}/{action}", headers=auth_headers)
    finally:
        event.remove(database.engine.sync_engine, "before_cursor_execute", delete_first)
    assert res.status_code == 404


def test_generate_locks_the_file_before_reading_it(
    client, auth_headers, pid, project_dir, monkeypatch
):
    (project_dir / "w.py").write_text(SOURCE)
    order: list[str] = []
    real_read, real_lock = patches_api.read_beneath, patches_api._file_lock

    @contextlib.asynccontextmanager
    async def lock(*args):
        async with real_lock(*args):
            order.append("lock")
            yield

    def read(root, rel, max_bytes):
        if rel == "w.py":
            order.append("read")
        return real_read(root, rel, max_bytes)

    monkeypatch.setattr(patches_api, "_file_lock", lock)
    monkeypatch.setattr(patches_api, "read_beneath", read)
    _generate(client, auth_headers, pid)
    assert order == ["lock", "read"]


@pytest.mark.skipif(not PG_URL, reason="advisory locks need Postgres")
def test_file_lock_serialises_two_transactions_on_postgres():
    async def scenario() -> None:
        async with database.AsyncSessionLocal() as first, database.AsyncSessionLocal() as second:
            await patches_api._advisory_lock(first, "p", "/a.py")
            await patches_api._advisory_lock(second, "p", "/b.py")  # another file: not blocked
            await second.commit()
            waiting = asyncio.create_task(patches_api._advisory_lock(second, "p", "/a.py"))
            await asyncio.sleep(0.3)
            assert not waiting.done()
            await first.commit()
            await asyncio.wait_for(waiting, 5)

    asyncio.run(scenario())


def test_concurrent_generates_leave_the_newer_content_stored(
    client, auth_headers, pid, project_dir, monkeypatch
):
    path = project_dir / "w.py"
    path.write_text(SOURCE)
    real = patches_api.get_patch_generator()
    reading_old, release = threading.Event(), threading.Event()

    class SlowFirst:
        def generate(self, code, **kwargs):
            found = real.generate(code, **kwargs)
            if not reading_old.is_set():
                reading_old.set()
                assert release.wait(10)
            return found

    monkeypatch.setattr(patches_api, "get_patch_generator", SlowFirst)
    results: dict[str, list[dict]] = {}

    def request(name: str) -> threading.Thread:
        thread = threading.Thread(
            target=lambda: results.update({name: _generate(client, auth_headers, pid)})
        )
        thread.start()
        return thread

    old = request("old")
    assert reading_old.wait(10)
    path.write_text("# moved down\n" + SOURCE)
    new = request("new")
    new.join(1)  # without a lock it finishes here, and "old" then overwrites it
    release.set()
    old.join(10)
    new.join(10)
    listed = client.get(f"/api/v1/patches/{pid}", headers=auth_headers).json()
    assert {p["patch_id"] for p in listed} == {p["patch_id"] for p in results["new"]}


def test_slow_generate_does_not_block_other_files(
    client, auth_headers, pid, project_dir, monkeypatch
):
    (project_dir / "w.py").write_text(SOURCE)
    (project_dir / "other.py").write_text(SOURCE)
    other = _generate(client, auth_headers, pid, "other.py")[0]["patch_id"]
    real = patches_api.get_patch_generator()
    scanning, release = threading.Event(), threading.Event()

    class Slow:
        def generate(self, code, **kwargs):
            scanning.set()
            assert release.wait(20)
            return real.generate(code, **kwargs)

    monkeypatch.setattr(patches_api, "get_patch_generator", Slow)
    slow = threading.Thread(target=lambda: _generate(client, auth_headers, pid))
    slow.start()
    try:
        assert scanning.wait(10)
        res = client.post(f"/api/v1/patches/{pid}/{other}/accept", headers=auth_headers)
        assert res.status_code == 200
    finally:
        release.set()
        slow.join(10)
    assert not patches_api._file_locks  # no entry outlives its requests


def test_postgres_lock_uses_its_own_two_key_namespace():
    calls: list[tuple[str, dict]] = []

    class Db:
        async def execute(self, statement, params):
            calls.append((str(statement), params))

    asyncio.run(patches_api._advisory_lock(Db(), "p1", "/r/a.py"))
    [(sql, params)] = calls
    assert "pg_advisory_xact_lock(:ns, hashtext(:k))" in sql
    assert params == {"ns": patches_api.PATCH_LOCK_NAMESPACE, "k": "p1:/r/a.py"}
    assert patches_api.PATCH_LOCK_NAMESPACE != 0x41584D


def test_generate_refuses_a_symlink_swapped_in_after_the_path_check(
    client, auth_headers, pid, project_dir, tmp_path, monkeypatch
):
    victim = tmp_path / "victim.py"
    victim.write_text(SOURCE)
    (project_dir / "w.py").write_text("def mine():\n    return 1\n")
    real = patches_api.resolve_in_project

    def check_then_swap(*args, **kwargs):
        path = real(*args, **kwargs)
        path.unlink()
        path.symlink_to(victim)
        return path

    monkeypatch.setattr(patches_api, "resolve_in_project", check_then_swap)
    res = client.post(
        f"/api/v1/patches/{pid}/generate", json={"file_path": "w.py"}, headers=auth_headers
    )
    assert res.status_code == 400
    assert client.get(f"/api/v1/patches/{pid}", headers=auth_headers).json() == []


def test_generate_refuses_an_oversized_file(client, auth_headers, pid, project_dir):
    (project_dir / "w.py").write_bytes(b"#" * (MAX_FILE_BYTES + 1))
    res = client.post(
        f"/api/v1/patches/{pid}/generate", json={"file_path": "w.py"}, headers=auth_headers
    )
    assert res.status_code == 413


def test_diff_headers_are_relative_to_the_project(client, auth_headers, pid, project_dir):
    (project_dir / "pkg").mkdir()
    (project_dir / "pkg" / "w.py").write_text(SOURCE)
    for p in _generate(client, auth_headers, pid, "pkg/w.py"):
        assert p["diff"].splitlines()[:2] == ["--- a/pkg/w.py", "+++ b/pkg/w.py"]
