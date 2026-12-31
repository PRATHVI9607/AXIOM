"""Vector storage for function embeddings: ChromaDB with in-memory numpy fallback (PRD §7.2/§7.12).

All methods are synchronous/blocking — call them via ``run_in_executor``. Each
(provider, dimension) pair gets its own collection so differently-sized vectors
never collide; ids are namespaced ``{project_id}:{function_id}``.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Sequence
from typing import Any
from urllib.parse import urlparse

import numpy as np

from axiom.core.config import Settings, get_settings
from axiom.services.embed_service import FALLBACK_TAG, vector_tag

logger = logging.getLogger(__name__)

COLLECTION_PREFIX = "axiom_fn"
UPSERT_BATCH = 1000  # under Chroma's maximum batch size


META_KEYS = (
    "id",
    "function_name",
    "qualified_name",
    "file_path",
    "language",
    "lines",
    "content_hash",
)


def _scalar_meta(meta: dict[str, Any], project_id: str) -> dict[str, Any]:
    """Whitelisted scalar metadata only: never source text (Chroma may be remote)."""
    clean = {k: meta[k] for k in META_KEYS if isinstance(meta.get(k), (str, int, float, bool))}
    # Names can be source text (test titles, string keys, routes): only the parser's public spelling
    # leaves. Both keys stay, because Chroma merges metadata: dropping one would keep its old value.
    name = meta.get("public_name") or meta.get("qualified_name") or meta.get("function_name")
    if name:
        clean["function_name"] = clean["qualified_name"] = str(name)
    clean["project_id"] = project_id
    return clean


def _unit(vec: list[float]) -> np.ndarray:
    arr = np.asarray(vec, dtype=np.float32)
    n = float(np.linalg.norm(arr))
    return arr / n if n else arr


class VectorStore:
    """Per-(vector-space tag, dim) collections with graceful fallback to process memory."""

    def __init__(self, settings: Settings | None = None, *, memory_only: bool = False) -> None:
        self.settings = settings or get_settings()
        self._client: Any = None
        self._chroma_ok: bool | None = False if memory_only else None  # None = not probed yet
        self._collections: dict[str, Any] = {}
        # name -> {namespaced id -> (unit vector, metadata)}
        self._mem: dict[str, dict[str, tuple[np.ndarray, dict[str, Any]]]] = {}
        self._lock = threading.RLock()

    # ── backend selection ───────────────────────────────
    def _chroma(self) -> Any:
        """Connected Chroma client, or None (probed once) when unavailable."""
        if self._chroma_ok is not None:
            return self._client if self._chroma_ok else None
        try:
            import chromadb

            parsed = urlparse(self.settings.chroma_url)
            client = chromadb.HttpClient(
                host=parsed.hostname or "localhost", port=parsed.port or 8001
            )
            client.heartbeat()
            self._client, self._chroma_ok = client, True
            logger.info("Connected to ChromaDB at %s", self.settings.chroma_url)
        except Exception as exc:  # noqa: BLE001 - chromadb raises many types; degrade to memory
            logger.warning("ChromaDB unavailable (%s); using in-memory vector store", exc)
            self._chroma_ok = False
        return self._client if self._chroma_ok else None

    @staticmethod
    def _name(provider: str, dim: int) -> str:
        return f"{COLLECTION_PREFIX}_{provider}_{dim}"

    def _collection(self, name: str) -> Any:
        client = self._chroma()
        if client is None:
            return None
        if name not in self._collections:
            self._collections[name] = client.get_or_create_collection(
                name=name, metadata={"hnsw:space": "cosine"}
            )
        return self._collections[name]

    def _chroma_failed(self, exc: Exception) -> None:
        logger.warning("ChromaDB call failed (%s); switching to in-memory store", exc)
        self._chroma_ok = False

    # ── API ─────────────────────────────────────────────
    def upsert(
        self,
        project_id: str,
        function_id: str,
        embedding: list[float],
        metadata: dict[str, Any],
        provider: str = "fallback",
    ) -> None:
        """Insert or replace one function's vector."""
        self.upsert_many(project_id, [(function_id, embedding, metadata)], provider)

    def upsert_many(
        self,
        project_id: str,
        items: Sequence[tuple[str, list[float], dict[str, Any]]],
        provider: str = "fallback",
    ) -> None:
        """Insert or replace many (function_id, vector, metadata) in as few writes as possible."""
        by_name: dict[str, list[tuple[str, list[float], dict[str, Any]]]] = {}
        for function_id, embedding, metadata in items:
            row = (f"{project_id}:{function_id}", embedding, _scalar_meta(metadata, project_id))
            by_name.setdefault(self._name(provider, len(embedding)), []).append(row)
        for name, rows in by_name.items():
            try:
                col = self._collection(name)
                if col is not None:
                    for i in range(0, len(rows), UPSERT_BATCH):
                        ids, embeddings, metas = zip(*rows[i : i + UPSERT_BATCH], strict=True)
                        col.upsert(
                            ids=list(ids), embeddings=list(embeddings), metadatas=list(metas)
                        )
                    continue
            except Exception as exc:  # noqa: BLE001
                self._chroma_failed(exc)
            with self._lock:
                store = self._mem.setdefault(name, {})
                store.update({key: (_unit(vec), meta) for key, vec, meta in rows})

    def query_similar(
        self,
        project_id: str,
        embedding: list[float],
        top_k: int = 5,
        provider: str = "fallback",
    ) -> list[dict[str, Any]]:
        """Top-K most similar functions within a project (cosine distance, ascending)."""
        name = self._name(provider, len(embedding))
        try:
            col = self._collection(name)
            if col is not None:
                res = col.query(
                    query_embeddings=[embedding], n_results=top_k, where={"project_id": project_id}
                )
                prefix = f"{project_id}:"
                return [
                    {"function_id": i[len(prefix) :], "distance": d, "metadata": m}
                    for i, d, m in zip(
                        res["ids"][0], res["distances"][0], res["metadatas"][0], strict=False
                    )
                ]
        except Exception as exc:  # noqa: BLE001
            self._chroma_failed(exc)
        prefix = f"{project_id}:"
        with self._lock:
            items = [(k, v) for k, v in self._mem.get(name, {}).items() if k.startswith(prefix)]
        if not items:
            return []
        q = _unit(embedding)
        mat = np.stack([v[0] for _, v in items])
        dist = 1.0 - mat @ q
        order = np.argsort(dist)[:top_k]
        return [
            {
                "function_id": items[i][0][len(prefix) :],
                "distance": float(dist[i]),
                "metadata": items[i][1][1],
            }
            for i in order
        ]

    def get(
        self, project_id: str, function_id: str, dim: int, provider: str = "fallback"
    ) -> list[float] | None:
        """Stored vector for a function (unit-normalised in the memory backend)."""
        name = self._name(provider, dim)
        key = f"{project_id}:{function_id}"
        try:
            col = self._collection(name)
            if col is not None:
                emb = col.get(ids=[key], include=["embeddings"]).get("embeddings")
                # chromadb returns numpy arrays — compare with len(), not truthiness.
                if emb is None or len(emb) == 0:
                    return None
                return [float(x) for x in emb[0]]
        except Exception as exc:  # noqa: BLE001
            self._chroma_failed(exc)
        with self._lock:
            hit = self._mem.get(name, {}).get(key)
        return [float(x) for x in hit[0]] if hit else None

    def _names(self) -> list[str]:
        """Collections of the configured vector space, then the hashing fallback's.

        Collections left over from another model or provider are never read.
        """
        with self._lock:
            names = list(self._mem)
        if self._chroma() is not None:
            try:
                names += [n for n in self._known_collections() if n not in names]
            except Exception as exc:  # noqa: BLE001
                self._chroma_failed(exc)
        tags = [vector_tag(self.settings), FALLBACK_TAG]
        current = [(n, *n[len(COLLECTION_PREFIX) + 1 :].rpartition("_")[::2]) for n in names]
        usable = [(n, t, int(d)) for n, t, d in current if t in tags and d.isdigit()]
        return [n for n, _, _ in sorted(usable, key=lambda x: tags.index(x[1]))]

    def similar(self, project_id: str, function_id: str, top_k: int = 5) -> list[dict[str, Any]]:
        """Nearest neighbours of a stored function (itself included), [] if it has no vector."""
        for name in self._names():
            tag, _, dim = name[len(COLLECTION_PREFIX) + 1 :].rpartition("_")
            vec = self.get(project_id, function_id, int(dim), tag)
            if vec is not None:
                return self.query_similar(project_id, vec, top_k, tag)
        return []

    def search(
        self, project_id: str, vector: list[float], top_k: int, provider: str
    ) -> list[tuple[str, float]]:
        """(function_id, cosine similarity) of the vectors closest to a query, best first."""
        hits = self.query_similar(project_id, vector, top_k, provider)
        return [(h["function_id"], 1.0 - float(h["distance"])) for h in hits]

    def indexed_ids(self, project_id: str, provider: str, dim: int | None = None) -> set[str]:
        """Function ids of the project that have a vector under ``provider``.

        With ``dim`` only vectors of that size count: any other cannot match a query.
        """
        prefix = f"{project_id}:"
        out: set[str] = set()
        head = f"{COLLECTION_PREFIX}_{provider}_"

        def wanted(name: str) -> bool:
            return name.startswith(head) and (dim is None or name == f"{head}{dim}")

        with self._lock:
            for name, items in self._mem.items():
                if wanted(name):
                    out.update(k[len(prefix) :] for k in items if k.startswith(prefix))
        if self._chroma() is not None:
            try:
                for name in self._known_collections():
                    if wanted(name):
                        res = self._collection(name).get(
                            where={"project_id": project_id}, include=[]
                        )
                        out.update(k[len(prefix) :] for k in res["ids"])
            except Exception as exc:  # noqa: BLE001
                self._chroma_failed(exc)
        return out

    def delete_functions(self, project_id: str, function_ids: list[str]) -> None:
        """Remove specific functions' vectors from every collection."""
        keys = [f"{project_id}:{f}" for f in function_ids]
        if not keys:
            return
        with self._lock:
            for store in self._mem.values():
                for k in keys:
                    store.pop(k, None)
        if self._chroma_ok:
            try:
                for name in list(self._known_collections()):
                    self._collection(name).delete(ids=keys)
            except Exception as exc:  # noqa: BLE001
                self._chroma_failed(exc)

    def delete_project(self, project_id: str) -> None:
        """Remove every vector belonging to a project."""
        prefix = f"{project_id}:"
        with self._lock:
            for store in self._mem.values():
                for k in [k for k in store if k.startswith(prefix)]:
                    del store[k]
        if self._chroma_ok:
            try:
                for name in list(self._known_collections()):
                    self._collection(name).delete(where={"project_id": project_id})
            except Exception as exc:  # noqa: BLE001
                self._chroma_failed(exc)

    def get_many(
        self, project_id: str, function_ids: list[str]
    ) -> dict[str, tuple[np.ndarray, str]]:
        """Stored non-fallback vectors as {function_id: (vector, tag)}, configured space only."""
        out: dict[str, tuple[np.ndarray, str]] = {}
        keys = [f"{project_id}:{i}" for i in function_ids]
        for name in self._names():
            provider = name[len(COLLECTION_PREFIX) + 1 :].rpartition("_")[0]
            if provider == FALLBACK_TAG:
                continue
            found: dict[str, Any] = {}
            try:
                col = self._collection(name)
                if col is not None:
                    res = col.get(ids=keys, include=["embeddings"])
                    embs = res.get("embeddings")
                    found = {
                        k: e for k, e in zip(res["ids"], [] if embs is None else embs, strict=False)
                    }
            except Exception as exc:  # noqa: BLE001
                self._chroma_failed(exc)
            if not found:
                with self._lock:
                    mem = self._mem.get(name, {})
                    found = {k: mem[k][0] for k in keys if k in mem}
            for k, e in found.items():
                out.setdefault(
                    k[len(project_id) + 1 :], (np.asarray(e, dtype=np.float32), provider)
                )
        return out

    def _known_collections(self) -> list[str]:
        client = self._client
        return [
            c.name if hasattr(c, "name") else str(c)
            for c in client.list_collections()
            if (c.name if hasattr(c, "name") else str(c)).startswith(COLLECTION_PREFIX)
        ]


_store: VectorStore | None = None


def get_vector_store() -> VectorStore:
    """Process-wide VectorStore singleton."""
    global _store
    if _store is None:
        _store = VectorStore()
    return _store
