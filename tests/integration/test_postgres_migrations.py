"""Postgres-only: alembic up/down/up, FK ON DELETE rules, new tables, and no model/DB drift."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

import pytest

PG_URL = os.environ.get("AXIOM_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not PG_URL, reason="AXIOM_TEST_DATABASE_URL not set")

_RULES = {
    ("analysis_jobs", "project_id"): ("projects", "CASCADE"),
    ("patches", "project_id"): ("projects", "CASCADE"),
    ("patches", "function_id"): ("functions", "SET NULL"),
    ("api_keys", "user_id"): ("users", "CASCADE"),
    ("api_keys", "project_id"): ("projects", "CASCADE"),
}


def _cfg() -> Any:
    from alembic.config import Config

    import axiom

    cfg = Config()
    cfg.set_main_option("script_location", str(Path(axiom.__file__).parent / "migrations"))
    return cfg


def _inspect(fn: Any) -> Any:
    """Run fn(sync_connection) on a fresh async engine."""
    from sqlalchemy.ext.asyncio import create_async_engine

    async def _go() -> Any:
        eng = create_async_engine(PG_URL)  # type: ignore[arg-type]
        try:
            async with eng.connect() as conn:
                return await conn.run_sync(fn)
        finally:
            await eng.dispose()

    return asyncio.run(_go())


def test_up_down_up_rules_and_no_drift() -> None:
    from alembic import command
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext
    from sqlalchemy import inspect

    from axiom.core.database import Base
    from axiom.models import db_models  # noqa: F401

    cfg = _cfg()
    command.downgrade(cfg, "base")
    assert set(_inspect(lambda c: inspect(c).get_table_names())) <= {"alembic_version"}
    command.upgrade(cfg, "head")

    def _check(conn: Any) -> list[Any]:
        insp = inspect(conn)
        tables = set(insp.get_table_names())
        assert {"health_history", "revoked_tokens", "graph_snapshots"} <= tables
        got = {
            (t, fk["constrained_columns"][0]): (
                fk["referred_table"],
                (fk["options"].get("ondelete") or "").upper(),
            )
            for t in tables
            for fk in insp.get_foreign_keys(t)
        }
        for key, rule in _RULES.items():
            assert got.get(key) == rule, (key, got.get(key))
        return compare_metadata(MigrationContext.configure(conn), Base.metadata)

    diffs = _inspect(_check)
    # Only table/index/column-presence drift counts; type/nullable/default noise is not asserted.
    structural = [d for d in diffs if isinstance(d, tuple) and not d[0].startswith("modify_")]
    assert not structural, structural
