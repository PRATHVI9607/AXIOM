"""Persists per-project analysis state (functions + intent graph) as a compressed DB snapshot."""

from __future__ import annotations

import asyncio
import json
import logging
import zlib
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete as sa_delete
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from axiom.core import database
from axiom.models.db_models import GraphSnapshot, HealthHistory

logger = logging.getLogger(__name__)


HIGH_RISK = 0.7
MEDIUM_RISK = 0.4
HISTORY_DAYS = 90


class GraphLoadError(RuntimeError):
    """A snapshot exists (or the DB was queried) but could not be read."""


class VersionConflict(RuntimeError):
    """Another writer saved a newer snapshot than the one this save was based on."""


def risk_bands(scores: Iterable[float]) -> tuple[int, int, int]:
    """(high, medium, low) counts using the shared bands: high >= 0.7, medium >= 0.4."""
    high = medium = low = 0
    for s in scores:
        if s >= HIGH_RISK:
            high += 1
        elif s >= MEDIUM_RISK:
            medium += 1
        else:
            low += 1
    return high, medium, low


def dumps(value: Any) -> str:
    """Compact JSON, as snapshots hold it."""
    return json.dumps(value, separators=(",", ":"))


def compress(text: str) -> bytes:
    """Snapshot payload of already serialized state."""
    return zlib.compress(text.encode(), level=6)


def encode(state: dict[str, Any]) -> bytes:
    """JSON-encode and zlib-compress a state dict."""
    return compress(dumps(state))


def decode(payload: bytes) -> dict[str, Any]:
    """Inverse of :func:`encode`."""
    state: dict[str, Any] = json.loads(zlib.decompress(payload))
    return state


async def db_version(project_id: str) -> int | None:
    """Stored snapshot version via a cheap SELECT, or None if absent or the DB errors."""
    try:
        async with database.AsyncSessionLocal() as session:
            return (
                await session.execute(
                    select(GraphSnapshot.version).where(GraphSnapshot.project_id == project_id)
                )
            ).scalar_one_or_none()
    except SQLAlchemyError as exc:
        logger.warning("Could not read snapshot version for %s: %s", project_id, exc)
        return None


async def save(
    project_id: str,
    state: dict[str, Any] | bytes,
    version: int,
    node_count: int,
    edge_count: int,
    health: float,
    *,
    bands: tuple[int, int, int] | None = None,
    expected_version: int | None = None,
) -> bool:
    """Upsert the snapshot (``state`` may be pre-encoded bytes). False on any error.

    With ``bands`` (high, medium, low) a health_history row is inserted in the same
    transaction and rows older than 90 days are pruned. With ``expected_version`` the
    write is optimistic (0 = no row expected); VersionConflict if another writer won.
    """
    try:
        payload = (
            state
            if isinstance(state, bytes)
            else await asyncio.get_running_loop().run_in_executor(None, encode, state)
        )
        async with database.AsyncSessionLocal() as session:
            fields = {
                "version": version,
                "node_count": node_count,
                "edge_count": edge_count,
                "health": health,
                "payload": payload,
            }
            if expected_version is None:
                row = await session.get(GraphSnapshot, project_id)
                if row is None:
                    row = GraphSnapshot(project_id=project_id)
                    session.add(row)
                for k, v in fields.items():
                    setattr(row, k, v)
            elif expected_version == 0:
                session.add(GraphSnapshot(project_id=project_id, **fields))
            else:
                res = await session.execute(
                    update(GraphSnapshot)
                    .where(
                        GraphSnapshot.project_id == project_id,
                        GraphSnapshot.version == expected_version,
                    )
                    .values(**fields)
                )
                if res.rowcount == 0:  # type: ignore[attr-defined]
                    raise VersionConflict(project_id)
            if bands is not None:
                session.add(
                    HealthHistory(
                        project_id=project_id,
                        version=version,
                        score=health,
                        high=bands[0],
                        medium=bands[1],
                        low=bands[2],
                    )
                )
                await session.execute(
                    sa_delete(HealthHistory).where(
                        HealthHistory.project_id == project_id,
                        HealthHistory.created_at < datetime.now(UTC) - timedelta(days=HISTORY_DAYS),
                    )
                )
            try:
                await session.commit()
            except IntegrityError:
                await session.rollback()
                if expected_version == 0 and await db_version(project_id) is not None:
                    raise VersionConflict(project_id) from None
                raise
        return True
    except VersionConflict:
        raise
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
