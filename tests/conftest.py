"""Shared pytest fixtures: isolated SQLite DB, per-test settings, fake worker, users, client."""

from __future__ import annotations

import os
import random
import shutil
import sqlite3
import sys
import tempfile
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

# Point the app at a throwaway SQLite DB before any axiom import reads settings.
_tmp = tempfile.mkdtemp()
DB_PATH = Path(_tmp) / "test.db"
# AXIOM_TEST_DATABASE_URL (postgresql+asyncpg://...) runs the suite on real Postgres instead.
PG_URL = os.environ.get("AXIOM_TEST_DATABASE_URL")
# The Postgres run drops and recreates the public schema: never point it at a real database.
if PG_URL and "test" not in PG_URL.rsplit("/", 1)[-1].split("?")[0]:
    raise RuntimeError(
        f"AXIOM_TEST_DATABASE_URL must name a throwaway database containing 'test' (got {PG_URL!r})"
    )
os.environ["DATABASE_URL"] = PG_URL or f"sqlite+aiosqlite:///{DB_PATH}"
os.environ["AXIOM_JWT_DEV_SECRET"] = "test-secret-key-that-is-long-enough-32b"
os.environ["AXIOM_EBPF_ENABLED"] = "false"
os.environ["AXIOM_EMBED_PROVIDER"] = "local"  # never depend on a running Ollama
os.environ["AXIOM_ALLOWED_HOSTS"] = "localhost,127.0.0.1,testserver"
# Exercise the real auth path by default; tests flip it via `set_env`.
os.environ["AXIOM_AUTH_REQUIRED"] = "true"
# TestClient reports a non-loopback server ("testserver"); BindGuardMiddleware tests opt back in.
os.environ["AXIOM_ALLOW_INSECURE"] = "true"

_TABLES = [
    "login_attempts",
    "health_history",
    "graph_snapshots",
    "patches",
    "analysis_jobs",
    "api_keys",
    "functions",
    "projects",
    "users",
]


@pytest.fixture(scope="session", autouse=True)
def _create_schema() -> Iterator[None]:
    """Create tables once for the whole test session (sync engine: no loop coupling)."""
    if PG_URL:
        from sqlalchemy.ext.asyncio import create_async_engine
        from sqlalchemy.pool import NullPool

        from axiom.core import database

        # Tests drive the app from several event loops; pooled asyncpg connections are loop-bound.
        database.engine = create_async_engine(PG_URL, poolclass=NullPool)
        database.AsyncSessionLocal.configure(bind=database.engine)
    if PG_URL:  # fresh schema through the real migrations
        import asyncio

        import asyncpg

        from axiom.cli import run_migrations

        async def _reset() -> None:
            con = await asyncpg.connect(PG_URL.replace("+asyncpg", ""))
            try:
                await con.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
            finally:
                await con.close()

        asyncio.run(_reset())
        run_migrations()
        yield
        return
    from axiom.cli import run_migrations

    run_migrations()  # the schema operators get, not the one the models describe
    yield


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Remove the throwaway DB directory; /tmp is often RAM-backed and runs add up."""
    shutil.rmtree(_tmp, ignore_errors=True)


def _pg_sql(query: str, params: tuple[Any, ...]) -> list[tuple[Any, ...]]:
    """Run raw SQL on Postgres (`?` placeholders -> `$n`); autocommit, fresh loop per call."""
    import asyncio
    import itertools

    import asyncpg

    n = itertools.count(1)
    query = "".join(f"${next(n)}" if c == "?" else c for c in query)

    async def _run() -> list[tuple[Any, ...]]:
        assert PG_URL
        con = await asyncpg.connect(PG_URL.replace("+asyncpg", ""))
        try:
            return [tuple(r) for r in await con.fetch(query, *params)]
        finally:
            await con.close()

    return asyncio.run(_run())


def sql(query: str, *params: Any) -> list[tuple[Any, ...]]:
    """Run raw SQL against the test DB (SQLite: FKs off so fixtures can insert freely)."""
    if PG_URL:
        return _pg_sql(query, params)
    con = sqlite3.connect(DB_PATH)
    try:
        con.execute("PRAGMA foreign_keys=OFF")
        rows = con.execute(query, params).fetchall()
        con.commit()
        return rows
    finally:
        con.close()


_SINGLETONS = [
    ("axiom.services.embed_service", "_embedder"),
    ("axiom.services.ebpf_service", "_client"),
    ("axiom.services.gnn_service", "_engine"),
    ("axiom.services.patch_service", "_generator"),
    ("axiom.services.predict_service", "_predictor"),
    ("axiom.services.vector_store", "_store"),
    ("axiom.workers.analysis_worker", "_worker"),
]


@pytest.fixture(autouse=True)
def _isolate(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[None]:
    """Fresh settings cache + empty tables + reset module-level state for every test."""
    from axiom.api import health
    from axiom.core import database
    from axiom.core.config import environment_settings
    from axiom.services import insight_cache

    connected = database.engine, database.bound_url
    # one embedding cache per test, never the developer's own
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path_factory.mktemp("xdg")))
    environment_settings.cache_clear()
    if PG_URL:
        sql(
            "DO $$ BEGIN EXECUTE (SELECT 'TRUNCATE ' || string_agg(quote_ident(tablename), ',')"
            " || ' CASCADE' FROM pg_tables WHERE schemaname='public'"
            " AND tablename <> 'alembic_version'); END $$"
        )
    else:
        for t in _TABLES:
            sql(f"DELETE FROM {t}")
    health._ebpf_cache = (0.0, False)
    # singletons keep the settings and state of whichever test created them
    for module, name in _SINGLETONS:
        monkeypatch.setattr(f"{module}.{name}", None)
    yield
    insight_cache._POOL.submit(int).result()  # its one thread may still serve this test
    if database.engine is not connected[0]:
        database.engine, database.bound_url = connected
        database.AsyncSessionLocal.configure(bind=database.engine)
    environment_settings.cache_clear()


@pytest.fixture
def set_env(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Set env vars (None unsets), rebuild settings and connect to the database they name;
    undone automatically."""
    from axiom.core import database
    from axiom.core.config import environment_settings

    def _set(**env: str | None) -> None:
        for k, v in env.items():
            if v is None:
                monkeypatch.delenv(k, raising=False)
            else:
                monkeypatch.setenv(k, v)
        environment_settings.cache_clear()
        if "DATABASE_URL" in env:
            database.bind(environment_settings().database_url)

    return _set


class FakeWorker:
    """Stand-in for AnalysisWorker honoring the pipeline contract, with canned graphs."""

    def __init__(self) -> None:
        self.graphs: dict[str, Any] = {}
        self.functions: dict[str, list[Any]] = {}
        self.dropped: list[str] = []
        self.calls: list[dict[str, Any]] = []
        self.fail = False
        self.gnn = SimpleNamespace(_model_ready=True, codebase_health=lambda g: 0.75)

    def get_graph(self, project_id: str) -> Any:
        return self.graphs.get(project_id)

    async def ensure_graph(self, project_id: str) -> Any:
        return self.graphs.get(project_id)

    async def ensure_functions(self, project_id: str) -> list[Any] | None:
        return self.functions.get(project_id) if project_id in self.graphs else None

    async def ensure_snapshot(self, project_id: str) -> tuple[Any, list[Any]] | None:
        if project_id not in self.graphs:
            return None
        return self.graphs[project_id], self.functions.get(project_id, [])

    def collect_source_files(self, root: str, languages: list[str] | None = None) -> list[str]:
        return [str(p) for p in Path(root).glob("*.py")]

    async def analyze_paths(self, project_id: str, paths: list[str], **kw: Any) -> Any:
        self.calls.append({"project_id": project_id, "paths": paths, **kw})
        if self.fail:
            raise ValueError("boom")
        return self.graphs.get(project_id, SimpleNamespace(nodes={})), [object()] * len(paths)

    async def analyze_function(
        self,
        project_id: str,
        function_id: str,
        include_guessed: bool = False,
        root: str | None = None,
    ) -> dict[str, Any]:
        graph = self.graphs.get(project_id)
        if graph is None or function_id not in graph.nodes:
            raise KeyError(function_id)
        n = graph.nodes[function_id]
        return {
            "function_id": n.id,
            "function_name": n.label,
            "risk_score": n.risk_score,
            "blast_radius": [],
            "analysis_time_ms": 1,
        }

    async def aclose(self) -> None:
        pass

    async def drop_project(self, project_id: str) -> None:
        self.dropped.append(project_id)
        self.graphs.pop(project_id, None)


@pytest.fixture
def worker(monkeypatch: pytest.MonkeyPatch) -> FakeWorker:
    """Install a FakeWorker everywhere `get_worker` was imported."""
    # a module first imported while the source is patched would keep the fake for good
    import axiom.main  # noqa: F401

    w = FakeWorker()
    for mod in (
        "axiom.workers.analysis_worker",
        "axiom.api.graph",
        "axiom.api.analysis",
        "axiom.api.insights",
        "axiom.api.projects",
        "axiom.api.search",
    ):
        monkeypatch.setattr(f"{mod}.get_worker", lambda: w)
    return w


@pytest.fixture
def client(worker: FakeWorker) -> Iterator[Any]:
    """TestClient running the app lifespan (single event loop, engine disposed on exit)."""
    from fastapi.testclient import TestClient

    from axiom.main import app

    with TestClient(app, base_url="http://127.0.0.1") as c:  # loopback listen address
        yield c


@pytest.fixture
def make_user() -> Callable[..., tuple[str, dict[str, str]]]:
    """Insert a user row; return (user_id, bearer headers)."""
    from axiom.core.security import create_access_token

    def _make(role: str = "developer", name: str | None = None) -> tuple[str, dict[str, str]]:
        uid = str(uuid.uuid4())
        name = name or f"u{uid[:6]}"
        sql(
            "INSERT INTO users (id, username, email, role, created_at) VALUES (?,?,?,?,CURRENT_TIMESTAMP)",
            uid,
            name,
            f"{name}@axiom.test",
            role,
        )
        token, _ = create_access_token(f"user:{uid}")
        return uid, {"Authorization": f"Bearer {token}"}

    return _make


@pytest.fixture
def auth_headers(make_user: Callable[..., tuple[str, dict[str, str]]]) -> dict[str, str]:
    """Headers for a fresh admin user."""
    return make_user("admin")[1]


@pytest.fixture
def project_dir(tmp_path: Path) -> Path:
    """A small project directory with one Python file."""
    root = tmp_path / "proj"
    root.mkdir()
    (root / "app.py").write_text(
        'def q(u):\n    return db.execute(f"SELECT * FROM t WHERE id={u}")\n'
    )
    return root


@pytest.fixture
def make_project(client: Any, project_dir: Path) -> Callable[[dict[str, str]], str]:
    """Create a project via the API for the given headers; returns its id."""

    def _make(headers: dict[str, str], root: Path | None = None) -> str:
        r = client.post(
            "/api/v1/projects",
            json={"name": "demo", "root_path": str(root or project_dir), "languages": ["python"]},
            headers=headers,
        )
        assert r.status_code == 201, r.text
        return str(r.json()["id"])

    return _make


def write_files(root: Path, files: dict[str, str]) -> None:
    """Write ``{relative path: text}`` under ``root``, creating folders."""
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")


async def insert_project(pid: str) -> None:
    """Insert a bare project row so snapshot/history foreign keys are satisfied."""
    from axiom.core import database
    from axiom.models.db_models import Project

    async with database.AsyncSessionLocal() as s:
        s.add(Project(id=pid, name=pid, root_path="/tmp", languages=[]))
        await s.commit()


# Tests that poke SQLite files directly (sqlite3 module / PRAGMA / x'..' blobs).
_SQLITE_ONLY = {"test_delete_cascades_on_sqlite", "test_migrations_upgrade_to_head_with_cascades"}


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Skip SQLite-only tests on Postgres; shuffle when AXIOM_TEST_SEED is set.

    Modules are shuffled, then the tests in each, so module-scoped fixtures run once.
    """
    coverage = sys.modules.get("coverage")
    if coverage is not None and coverage.Coverage.current() is not None:
        for it in items:
            if it.get_closest_marker("timed"):
                it.add_marker(pytest.mark.skip(reason="timed: run without --cov"))
    if seed := os.environ.get("AXIOM_TEST_SEED"):
        rng = random.Random(seed)
        order = {m: rng.random() for m in sorted({it.nodeid.split("::")[0] for it in items})}
        rng.shuffle(items)
        items.sort(key=lambda it: order[it.nodeid.split("::")[0]])
    if PG_URL:
        skip = pytest.mark.skip(reason="SQLite-only (see test_postgres_migrations.py)")
        for it in items:
            if it.name in _SQLITE_ONLY:
                it.add_marker(skip)
