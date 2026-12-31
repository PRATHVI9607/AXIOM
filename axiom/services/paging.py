"""Server-side search, sort and limit/offset for the list endpoints."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any, TypeVar

from pydantic import BaseModel

T = TypeVar("T")


class ListQuery(BaseModel):
    """Validated list parameters. The defaults return every row in the service's own order."""

    limit: int | None = None
    offset: int = 0
    q: str = ""
    sort: str = ""
    order: str = ""  # "asc" | "desc"; empty means descending except for text keys


def paginate(
    rows: Sequence[T],
    query: ListQuery,
    *,
    text: Callable[[T], str],
    keys: Mapping[str, Callable[[T], Any]],
) -> tuple[list[T], int]:
    """(page, total matching). `text` is what `q` searches; `keys` maps `sort` names to keys."""
    needle = query.q.lower()
    out = [r for r in rows if needle in text(r).lower()] if needle else list(rows)
    key = keys.get(query.sort)
    if key is not None and out:
        desc = query.order == "desc" or (not query.order and not isinstance(key(out[0]), str))
        out.sort(key=key, reverse=desc)  # stable: ties keep the service order
    end = None if query.limit is None else query.offset + query.limit
    return out[query.offset : end], len(out)
