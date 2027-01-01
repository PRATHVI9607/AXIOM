"""Async SQLAlchemy 2.0 engine, session factory, and FastAPI dependency."""

from __future__ import annotations

import errno
import logging
import sys
import zlib
from collections.abc import AsyncGenerator, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path

from sqlalchemy import event, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase
from starlette.requests import HTTPConnection

from axiom.core.config import get_settings

logger = logging.getLogger(__name__)


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""


def _ensure_sqlite_dir(url: str) -> None:
    """Create the parent directory for a SQLite file URL if needed."""
    if url.startswith("sqlite") and ":///" in url:
        db_path = url.split(":///", 1)[1]
        if db_path and db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)


def _make_engine(url: str) -> AsyncEngine:
    _ensure_sqlite_dir(url)
    made = create_async_engine(url, echo=False, pool_pre_ping=True, future=True)
    if not url.startswith("sqlite"):
        return made

    @event.listens_for(made.sync_engine, "connect")
    def _sqlite_pragmas(dbapi_conn, _record) -> None:  # type: ignore[no-untyped-def]
        """Enforce FK cascades and allow concurrent readers/writers on SQLite."""
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA busy_timeout=5000")
        if ":memory:" not in url:
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA synchronous=NORMAL")
        cur.close()

    return made


# The process talks to one database at a time: read `database.engine`, do not copy it.
bound_url = get_settings().database_url
engine = _make_engine(bound_url)

AsyncSessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)


def bind(url: str) -> None:
    """Use the database at `url` from now on. Dispose `engine` first if it was used."""
    global engine, bound_url
    if url != bound_url:
        engine, bound_url = _make_engine(url), url
        AsyncSessionLocal.configure(bind=engine)


async def get_db(conn: HTTPConnection) -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency yielding an async DB session with commit/rollback handling.

    Use it as `Depends(get_db, scope="function")`: by default FastAPI ends a dependency after
    the response is sent, so a client could be told "created" before the commit, or without it.
    """
    own = conn.app.state.settings
    if own is not None and own.database_url != bound_url:
        raise RuntimeError("This app's lifespan is not running, so its database is not connected")
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def ping() -> bool:
    """Return True if the database is reachable. Used by the health endpoint."""
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except (OSError, SQLAlchemyError) as exc:
        logger.warning("Database ping failed: %s", exc)
        return False


def is_postgres() -> bool:
    """True when the engine talks to PostgreSQL (multi-replica safe); SQLite = single process."""
    return engine.dialect.name == "postgresql"


async def lock_until_commit(db: AsyncSession, namespace: int, *names: str) -> None:
    """Make transactions that share one of `names` run one after the other, from here to their
    commit. Nothing to do on SQLite, where a write transaction already excludes every other."""
    if not is_postgres():
        return
    # in one order for everybody, so that two transactions never wait for each other
    for key in sorted({zlib.crc32(name.encode()) - 2**31 for name in names}):
        await db.execute(
            text("SELECT pg_advisory_xact_lock(:ns, :key)"), {"ns": namespace, "key": key}
        )


@contextmanager
def single_process_lock() -> Iterator[None]:
    """Hold an exclusive OS lock on the SQLite database for the server's lifetime.

    SQLite deployments rely on in-process asyncio locks, so a second server process (uvicorn
    --workers, gunicorn, another `axiom serve`) must fail to start. No-op for Postgres and
    in-memory databases. The OS drops the lock if the process dies.
    """
    db = engine.url.database
    if is_postgres() or not db or db == ":memory:":
        yield
        return
    with open(f"{db}.lock", "a+b") as handle:  # closing releases the lock
        try:
            if sys.platform == "win32":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            # "Somebody holds it" is EAGAIN/EACCES on POSIX, EACCES or lock violation on Windows.
            held = {errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES}
            if exc.errno not in held and getattr(exc, "winerror", None) != 33:
                raise RuntimeError(
                    f"The filesystem of the SQLite database {db!r} does not support file locks "
                    f"({exc}). SQLite is unsafe there: use a local disk or PostgreSQL."
                ) from exc
            raise RuntimeError(
                f"Another AXIOM process is already serving the SQLite database {db!r}. "
                "SQLite allows one server process: stop the other one, run one worker, "
                "or set DATABASE_URL to PostgreSQL."
            ) from exc
        yield


@asynccontextmanager
async def project_lock(project_id: str) -> AsyncGenerator[None, None]:
    """Cross-process lock for one project: a session advisory lock on a dedicated connection.

    No-op on SQLite, which is single-process by design (callers keep their asyncio.Lock).
    The lock waits server-side, so the event loop is never blocked; closing the connection
    releases it even if the process dies.
    """
    if not is_postgres():
        yield
        return
    async with engine.connect() as conn:
        conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
        key = {"k": project_id}
        await conn.execute(text("SELECT pg_advisory_lock(hashtext(:k))"), key)
        try:
            yield
        finally:
            await conn.execute(text("SELECT pg_advisory_unlock(hashtext(:k))"), key)
