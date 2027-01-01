"""Two workers sharing one DB: concurrent merges of different files must both survive."""

from __future__ import annotations

import asyncio
import os

import pytest

from axiom.core import database
from axiom.core.config import environment_settings
from axiom.services import graph_store
from axiom.services.embed_service import Embedder
from axiom.workers.analysis_worker import AnalysisWorker

PG = os.environ.get("AXIOM_TEST_POSTGRES_URL")


def make_worker() -> AnalysisWorker:
    w = AnalysisWorker()
    w.embedder = Embedder(w.embedder.settings)
    w.embedder.provider = "local"
    return w


async def add_project(pid: str) -> None:
    from axiom.models.db_models import Project

    async with database.AsyncSessionLocal() as s:
        s.add(Project(id=pid, name=pid, root_path="/tmp", languages=[]))
        await s.commit()


async def two_replicas_merge(pid: str, tmp_path) -> None:
    """Prime both workers on the same empty state, then merge different files concurrently."""
    await add_project(pid)
    a = tmp_path / "a.py"
    b = tmp_path / "b.py"
    a.write_text("def alpha():\n    return 1\n")
    b.write_text("def beta():\n    return 2\n")
    w1, w2 = make_worker(), make_worker()
    await w1._state(pid, allow_fresh=True)
    await w2._state(pid, allow_fresh=True)
    await asyncio.gather(w1.analyze_paths(pid, [str(a)]), w2.analyze_paths(pid, [str(b)]))
    state = await graph_store.load(pid)
    assert state is not None and len(state["files"]) == 2
    for w in (w1, w2):  # staleness: both replicas converge on the merged graph
        g = await w.ensure_graph(pid)
        assert g is not None and sorted(n.label for n in g.nodes.values()) == ["alpha", "beta"]
    assert state["version"] == 2


async def test_two_workers_sqlite(tmp_path):
    await two_replicas_merge("mr-sqlite", tmp_path)


async def test_stale_worker_reloads_before_merge(tmp_path):
    pid = "mr-stale"
    await add_project(pid)
    (tmp_path / "a.py").write_text("def alpha():\n    return 1\n")
    (tmp_path / "b.py").write_text("def beta():\n    return 2\n")
    w1, w2 = make_worker(), make_worker()
    await w1.analyze_paths(pid, [str(tmp_path / "a.py")])
    await w2.ensure_graph(pid)  # w2 caches v1
    await w1.analyze_paths(pid, [str(tmp_path / "b.py")])  # v2 behind w2's back
    g, _ = await w2.analyze_paths(pid, [str(tmp_path / "a.py")])  # unchanged file, stale cache
    assert sorted(n.label for n in g.nodes.values()) == ["alpha", "beta"]


@pytest.fixture
async def pg(monkeypatch):
    if not PG:
        pytest.skip("AXIOM_TEST_POSTGRES_URL not set")
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    eng = create_async_engine(PG)
    monkeypatch.setattr(database, "engine", eng)
    monkeypatch.setattr(
        database,
        "AsyncSessionLocal",
        async_sessionmaker(eng, expire_on_commit=False, autoflush=False),
    )
    environment_settings.cache_clear()
    yield eng
    await eng.dispose()


async def test_two_workers_postgres(pg, tmp_path):
    import uuid

    pid = str(uuid.uuid4())
    try:
        await two_replicas_merge(pid, tmp_path)
    finally:
        from sqlalchemy import text

        async with pg.begin() as c:
            await c.execute(text("DELETE FROM projects WHERE id=:p"), {"p": pid})


async def test_postgres_advisory_lock_serializes(pg):
    assert database.is_postgres()
    order: list[str] = []

    async def holder() -> None:
        async with database.project_lock("lock-x"):
            order.append("a-in")
            await asyncio.sleep(0.4)
            order.append("a-out")

    async def waiter() -> None:
        await asyncio.sleep(0.1)
        async with database.project_lock("lock-x"):
            order.append("b-in")

    await asyncio.gather(holder(), waiter())
    assert order == ["a-in", "a-out", "b-in"]
