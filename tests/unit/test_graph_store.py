"""Tests for graph snapshot persistence (zlib JSON upsert, tolerant of DB errors)."""

import pytest

from axiom.services import graph_store


async def make_project(pid: str) -> None:
    """Insert a bare project row so the snapshot FK is satisfied."""
    from axiom.core import database
    from axiom.models.db_models import Project

    async with database.AsyncSessionLocal() as s:
        s.add(Project(id=pid, name=pid, root_path="/tmp", languages=[]))
        await s.commit()


async def test_save_load_upsert_delete():
    pid = "gs-test-1"
    await make_project(pid)
    assert await graph_store.load(pid) is None
    state = {"files": {"a.py": [{"id": "x"}]}, "graph": None, "n": "é" * 1000}
    assert await graph_store.save(pid, state, 1, 2, 3, 0.9)
    got = await graph_store.load(pid)
    assert got["files"] == state["files"] and got["n"] == state["n"] and got["version"] == 1
    assert await graph_store.save(pid, {"files": {}}, 2, 0, 0, 1.0)  # upsert
    assert (await graph_store.load(pid))["files"] == {}
    await graph_store.delete(pid)
    assert await graph_store.load(pid) is None


async def test_unserializable_state_is_tolerated():
    await make_project("gs-test-2")
    assert await graph_store.save("gs-test-2", {"bad": object()}, 1, 0, 0, 1.0) is False


async def test_corrupt_payload_returns_none():
    from axiom.core import database
    from axiom.models.db_models import GraphSnapshot

    await make_project("gs-test-3")
    async with database.AsyncSessionLocal() as s:
        s.add(
            GraphSnapshot(
                project_id="gs-test-3",
                version=1,
                node_count=0,
                edge_count=0,
                health=1.0,
                payload=b"junk",
            )
        )
        await s.commit()
    assert await graph_store.load("gs-test-3") is None
    await graph_store.delete("gs-test-3")


async def test_db_error_never_raises(monkeypatch):
    from axiom.core import database

    def boom():
        raise __import__("sqlalchemy").exc.SQLAlchemyError("down")

    monkeypatch.setattr(database, "AsyncSessionLocal", boom)
    assert await graph_store.save("p", {}, 1, 0, 0, 1.0) is False
    assert await graph_store.load("p") is None
    await graph_store.delete("p")


async def test_missing_project_row_tolerated():
    assert await graph_store.save("no-such-project", {"a": 1}, 1, 0, 0, 1.0) is False


async def test_history_row_prune_and_optimistic_conflict():
    from sqlalchemy import select, text

    from axiom.core import database
    from axiom.models.db_models import HealthHistory

    pid = "gs-test-4"
    await make_project(pid)
    async with database.AsyncSessionLocal() as s:
        await s.execute(
            text(
                "INSERT INTO health_history (project_id, version, score, high, medium, low, created_at)"
                " VALUES (:p, 0, 0.1, 0, 0, 0, '2000-01-01 00:00:00')"
            ),
            {"p": pid},
        )
        await s.commit()
    assert graph_store.risk_bands([0.9, 0.7, 0.5, 0.4, 0.39, 0.0]) == (2, 2, 2)
    kw = {"bands": (1, 2, 3)}
    assert await graph_store.save(pid, {"a": 1}, 1, 0, 0, 0.8, expected_version=0, **kw)
    async with database.AsyncSessionLocal() as s:
        rows = (await s.execute(select(HealthHistory).where(HealthHistory.project_id == pid))).all()
    assert len(rows) == 1 and (rows[0][0].version, rows[0][0].high, rows[0][0].low) == (1, 1, 3)
    with pytest.raises(graph_store.VersionConflict):  # row exists, expected none
        await graph_store.save(pid, {"a": 2}, 1, 0, 0, 0.8, expected_version=0, **kw)
    with pytest.raises(graph_store.VersionConflict):  # stale base
        await graph_store.save(pid, {"a": 2}, 3, 0, 0, 0.8, expected_version=2, **kw)
    assert await graph_store.save(pid, {"a": 2}, 2, 0, 0, 0.8, expected_version=1, **kw)
    assert await graph_store.db_version(pid) == 2
