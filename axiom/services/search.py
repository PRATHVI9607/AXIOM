"""Natural-language code search over function embeddings, shared by the API and the CLI."""

from __future__ import annotations

import asyncio
import math
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache

from axiom.services.ast_service import ParsedFunction
from axiom.services.embed_service import FALLBACK_TAG, Embedder, _tokens
from axiom.services.vector_store import VectorStore


@dataclass
class SearchResult:
    """Ranked hits; ``semantic`` is False when only words were matched (no embedding model)."""

    semantic: bool
    indexed: int  # functions that could have matched, out of `total`
    total: int
    hits: list[tuple[ParsedFunction, float]]
    hint: str | None = None  # how to get semantic ranking back


# chosen on eval/embed (README, "Hybrid ranking")
RRF_K = 10
LEXICAL_WEIGHT = 0.2
POOL = 100  # how deep each ranking is read before fusing


@lru_cache(maxsize=50_000)
def _terms(name: str, path: str, source: str) -> Counter[str]:
    return Counter(_tokens(f"{name} {name} {path}\n{source}"))  # the name counts double


def bm25(
    functions: Sequence[ParsedFunction], query: str, k1: float = 1.5, b: float = 0.75
) -> list[tuple[str, float]]:
    """(function id, Okapi BM25 score) of every function sharing a word with ``query``."""
    docs = [_terms(f.qualified_name, f.file_path, f.source_text) for f in functions]
    lengths = [sum(d.values()) for d in docs]
    mean = sum(lengths) / max(1, len(docs)) or 1.0
    scores = [0.0] * len(docs)
    for term in set(_tokens(query)):
        hits = [(i, d[term]) for i, d in enumerate(docs) if term in d]
        idf = math.log(1 + (len(docs) - len(hits) + 0.5) / (len(hits) + 0.5))
        for i, tf in hits:
            scores[i] += idf * tf * (k1 + 1) / (tf + k1 * (1 - b + b * lengths[i] / mean))
    found = [(f.id, s) for f, s in zip(functions, scores, strict=True) if s > 0]
    return sorted(found, key=lambda x: -x[1])


def fuse(dense: Sequence[str], lexical: Sequence[str]) -> list[tuple[str, float]]:
    """Reciprocal-rank fusion below the best embedding hit, which stays first.

    Scores are relative to the best possible: 1.0 for the first, less for every other.
    """
    fused: dict[str, float] = {}
    for ranking, weight in ((dense, 1.0), (lexical, LEXICAL_WEIGHT)):
        for position, key in enumerate(ranking[:POOL], 1):
            fused[key] = fused.get(key, 0.0) + weight / (RRF_K + position)
    best = (1.0 + LEXICAL_WEIGHT) / (RRF_K + 1)
    out = {key: value / best for key, value in fused.items()}
    if dense:
        out[dense[0]] = 1.0
    return sorted(out.items(), key=lambda x: -x[1])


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

    ``lexical`` skips the provider (the caller could not index semantically). Without an
    embedding model the ranking is BM25 over names, paths and source.
    """
    loop = asyncio.get_running_loop()
    vector: list[float] = []
    tag = FALLBACK_TAG
    if not lexical:
        vector, tag = await embedder.embed_query(query)
    by_id = {f.id: f for f in functions}

    def lookup() -> SearchResult:
        if tag == FALLBACK_TAG:
            found = bm25(functions, query)[:k]
            top = found[0][1] if found else 1.0
            return SearchResult(
                semantic=False,
                indexed=len(by_id),
                total=len(by_id),
                hits=[(by_id[i], score / top) for i, score in found],
                hint=embedder.hint,
            )
        current = {i: f.content_hash for i, f in by_id.items()}
        fresh = by_id.keys() & store.indexed_ids(project_id, tag, len(vector), current)
        ranked: list[tuple[str, float]] = []
        if fresh:  # ask for enough to still have a full pool once outdated vectors are left out
            outdated = len(store.indexed_ids(project_id, tag, len(vector)) - fresh)
            hits = store.search(project_id, vector, max(k, POOL) + outdated, tag)
            dense = [i for i, _ in hits if i in fresh]
            ranked = fuse(dense, [i for i, _ in bm25(functions, query)])
        return SearchResult(
            semantic=True,
            indexed=len(fresh),
            total=len(by_id),
            hits=[(by_id[i], score) for i, score in ranked[:k]],
        )

    return await loop.run_in_executor(None, lookup)
