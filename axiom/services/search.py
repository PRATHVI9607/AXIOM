"""Natural-language code search over function embeddings, shared by the API and the CLI."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass

from axiom.services.ast_service import ParsedFunction
from axiom.services.embed_service import FALLBACK_TAG, Embedder, hash_embedding
from axiom.services.vector_store import VectorStore


@dataclass
class SearchResult:
    """Ranked hits; ``semantic`` is False when they come from the lexical hashing fallback."""

    semantic: bool
    indexed: int  # functions that could have matched, out of `total`
    total: int
    hits: list[tuple[ParsedFunction, float]]
    hint: str | None = None  # how to get semantic ranking back


def index_lexical(
    embedder: Embedder, store: VectorStore, project_id: str, functions: Sequence[ParsedFunction]
) -> None:
    """Give every function a hashing vector (CPU only, nothing leaves the machine). Blocking."""
    current = {f.id: f.content_hash for f in functions}
    have = store.indexed_ids(project_id, FALLBACK_TAG, current=current)
    rows = [
        (
            fn.id,
            hash_embedding(embedder.build_input(fn)),
            {"file_path": fn.file_path, "content_hash": fn.content_hash},
        )
        for fn in functions
        if fn.id not in have
    ]
    store.upsert_many(project_id, rows, FALLBACK_TAG)


async def search_functions(
    embedder: Embedder,
    store: VectorStore,
    project_id: str,
    functions: Sequence[ParsedFunction],
    query: str,
    k: int,
    *,
    lexical: bool = False,
) -> SearchResult:
    """The ``k`` functions of an indexed project closest to ``query``.

    ``lexical`` skips the provider (the caller could not index semantically).
    """
    loop = asyncio.get_running_loop()
    if lexical:
        vector, tag = hash_embedding(query), FALLBACK_TAG
    else:
        vector, tag = await embedder.embed_query(query)
    by_id = {f.id: f for f in functions}

    def lookup() -> SearchResult:
        if tag == FALLBACK_TAG:
            index_lexical(embedder, store, project_id, functions)
        current = {i: f.content_hash for i, f in by_id.items()}
        fresh = by_id.keys() & store.indexed_ids(project_id, tag, len(vector), current)
        hits = []
        if fresh:  # ask for enough to still have k once outdated vectors are left out
            outdated = len(store.indexed_ids(project_id, tag, len(vector)) - fresh)
            hits = store.search(project_id, vector, k + outdated, tag)
        return SearchResult(
            semantic=tag != FALLBACK_TAG,
            indexed=len(fresh),
            total=len(by_id),
            hits=[(by_id[i], score) for i, score in hits if i in fresh][:k],
            hint=embedder.hint if tag == FALLBACK_TAG else None,
        )

    return await loop.run_in_executor(None, lookup)
