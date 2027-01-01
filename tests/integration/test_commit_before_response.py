# An answer to a write is sent only once the write is stored.
"""The session commits before the response leaves, for every endpoint."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from axiom.core.database import get_db


def _sessions(dependant: Dependant) -> Iterator[Dependant]:
    for child in dependant.dependencies:
        if child.call is get_db:
            yield child
        yield from _sessions(child)


def _routes(routes: Any) -> Iterator[APIRoute]:
    for route in routes:
        if isinstance(route, APIRoute):
            yield route
        elif inner := getattr(route, "original_router", None) or getattr(route, "routes", None):
            yield from _routes(getattr(inner, "routes", inner))


def test_every_endpoint_commits_before_it_answers() -> None:
    from axiom.main import app

    found = [(r.path, d.scope) for r in _routes(app.routes) for d in _sessions(r.dependant)]
    assert len(found) > 20
    assert [path for path, scope in found if scope != "function"] == []


def test_a_failed_commit_is_not_answered_as_created(
    client: Any,
    make_user: Callable[..., tuple[str, dict[str, str]]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, headers = make_user()

    async def refuse(self: AsyncSession) -> None:
        raise OperationalError("COMMIT", {}, Exception("disk full"))

    answers: list[int] = []
    monkeypatch.setattr(AsyncSession, "commit", refuse)
    monkeypatch.setattr(client._transport, "raise_server_exceptions", False)
    body = {"name": "p", "root_path": str(tmp_path), "languages": ["python"]}
    answers.append(client.post("/api/v1/projects", json=body, headers=headers).status_code)
    monkeypatch.undo()
    assert answers == [500]
