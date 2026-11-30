"""Persists per-project analysis state (functions + intent graph) as a compressed DB snapshot."""

from __future__ import annotations

import asyncio
import json
import logging
import zlib
from typing import Any

from sqlalchemy import delete as sa_delete
from sqlalchemy.exc import SQLAlchemyError

from axiom.core import database
from axiom.models.db_models import GraphSnapshot

logger = logging.getLogger(__name__)


class GraphLoadError(RuntimeError):
    """A snapshot exists (or the DB was queried) but could not be read."""


def encode(state: dict[str, Any]) -> bytes:
    """JSON-encode and zlib-compress a state dict."""
    return zlib.compress(json.dumps(state, separators=(",", ":")).encode(), level=6)


def decode(payload: bytes) -> dict[str, Any]:
    """Inverse of :func:`encode`."""
    state: dict[str, Any] = json.loads(zlib.decompress(payload))
    return state


async def save(
    project_id: str,
    state: dict[str, Any] | bytes,
    version: int,
    node_count: int,
    edge_count: int,
    health: float,
) -> bool:
    """Upsert the snapshot (``state`` may be pre-encoded bytes). False on any error."""
    try:
        payload = (
            state
            if isinstance(state, bytes)
            else await asyncio.get_running_loop().run_in_executor(None, encode, state)
        )
        async with database.AsyncSessionLocal() as session:
            row = await session.get(GraphSnapshot, project_id)
            if row is None:
                row = GraphSnapshot(project_id=project_id)
                session.add(row)
            row.version, row.node_count, row.edge_count = version, node_count, edge_count
            row.health, row.payload = health, payload
            await session.commit()
        return True
    except (SQLAlchemyError, TypeError, ValueError, zlib.error) as exc:
        logger.warning("Could not persist graph for project %s: %s", project_id, exc)
        return False


async def load(project_id: str, *, strict: bool = False) -> dict[str, Any] | None:
    """Stored state dict, or None if absent. On read failure: None, or GraphLoadError if strict."""
    try:
        async with database.AsyncSessionLocal() as session:
            row = await session.get(GraphSnapshot, project_id)
            if row is None:
                return None
            version, payload = row.version, row.payload
        state = await asyncio.get_running_loop().run_in_executor(None, decode, payload)
        state.setdefault("version", version)
        return state
    except (SQLAlchemyError, ValueError, zlib.error) as exc:
        logger.warning("Could not load graph for project %s: %s", project_id, exc)
        if strict:
            raise GraphLoadError(str(exc)) from exc
        return None


async def delete(project_id: str) -> None:
    """Remove a project's snapshot (best effort)."""
    try:
        async with database.AsyncSessionLocal() as session:
            await session.execute(
                sa_delete(GraphSnapshot).where(GraphSnapshot.project_id == project_id)
            )
            await session.commit()
    except SQLAlchemyError as exc:
        logger.warning("Could not delete graph for project %s: %s", project_id, exc)
