"""Analysis orchestrator: AST -> embed -> GNN graph -> blast-radius prediction.

Runs off the request path (Critical Rule #3): parsing, graph building and
prediction go to thread pools; embedding is bounded-concurrency async I/O.
Per-project state (functions by file + graph + version) is merged incrementally
and persisted through ``graph_store``.

Concurrency: the per-project asyncio.Lock serializes one process. On PostgreSQL a session
advisory lock additionally serializes replicas, in-memory state is refreshed when the
stored snapshot is newer, and saves are optimistic (version-checked). SQLite is
single-process only: no cross-process guarantees.
"""

from __future__ import annotations

import asyncio
import errno
import functools
import hashlib
import json
import logging
import os
import threading
import time
import uuid
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from axiom.cli import is_test_path
from axiom.core import database
from axiom.core.config import get_settings
from axiom.core.safe_open import ProjectDir, read_beneath
from axiom.core.websocket import manager
from axiom.services import graph_store, insight_cache
from axiom.services.ast_service import (
    MAX_FILE_BYTES,
    ParsedFunction,
    ParseError,
    collect_source_files,
    get_parser,
)
from axiom.services.ebpf_service import get_tracer, runtime_edges
from axiom.services.embed_service import FALLBACK_TAG, get_embedder
from axiom.services.gnn_service import (
    SEMANTICALLY_SIMILAR,
    GNNEngine,
    GraphEdge,
    IntentGraph,
    get_gnn,
    prod_nodes,
    semantic_edges,
)
from axiom.services.predict_service import get_predictor
from axiom.services.scan_cache import rules_hash
from axiom.services.vector_store import get_vector_store

logger = logging.getLogger(__name__)

EMBED_CONCURRENCY = 8
PARSE_THREADS = 8
VEC_CACHE_MAX = 20_000
MAX_PROJECTS = 32


@dataclass
class ProjectState:
    """In-memory working set for one project."""

    files: dict[str, list[ParsedFunction]] = field(default_factory=dict)
    hashes: dict[str, str] = field(default_factory=dict)  # file path -> content sha256
    graph: IntentGraph | None = None
    version: int = 0
    persisted: int = 0  # last version known to be in the DB (optimistic-save base)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    dropped: bool = False
    runtime_sig: str = ""  # hash of the last fused runtime summary (in-memory only)

    def functions(self) -> list[ParsedFunction]:
        """All functions across files."""
        return [fn for fns in self.files.values() for fn in fns]

    def to_dict(self) -> dict[str, Any]:
        """JSON-safe form for graph_store."""
        return {
            "version": self.version,
            "hashes": self.hashes,
            "files": {p: [f.to_dict() for f in fns] for p, fns in self.files.items()},
            "graph": self.graph.to_dict() if self.graph else None,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ProjectState:
        """Inverse of to_dict."""
        st = cls(version=int(d.get("version", 0)), hashes=dict(d.get("hashes", {})))
        st.persisted = st.version
        st.files = {
            p: [ParsedFunction.from_dict(f) for f in fns] for p, fns in d.get("files", {}).items()
        }
        if d.get("graph"):
            st.graph = IntentGraph.from_dict(d["graph"])
            st.graph.version = st.version
        return st


_RT_COUNTS = ("file_access_count", "net_connect_count", "spawn_count", "priv_esc_count")


def _bucket(n: Any) -> int:
    """Coarse power-of-two bucket, so steady-state counter growth does not look like new data."""
    return 0 if not n or n <= 0 else 1 << int(n).bit_length()


def _runtime_sig(mapped: dict[str, dict[str, Any]]) -> str:
    """Hash of the mapped runtime features the graph uses, coarsely bucketed."""
    feats = []
    for rt in {id(v): v for v in mapped.values()}.values():
        hist = rt.get("syscall_hist") or {}
        total = sum(hist.values()) or 1
        feats.append(
            json.dumps(
                {
                    "c": [_bucket(rt.get(k)) for k in _RT_COUNTS],
                    "h": {k: round(v / total, 1) for k, v in sorted(hist.items())},
                    "p": sorted(rt.get("open_paths") or ()),
                }
            )
        )
    return hashlib.sha256("\n".join(sorted(feats)).encode()).hexdigest()


class AnalysisWorker:
    """Coordinates incremental analysis for projects."""

    def __init__(self) -> None:
        self.parser = get_parser()
        # Parser/rule upgrades re-parse unchanged files instead of reusing stale functions.
        self._rules = rules_hash().encode()
        self.embedder = get_embedder()
        self.gnn: GNNEngine = get_gnn()
        self.predictor = get_predictor()
        self.store = get_vector_store()
        self.tracer = get_tracer()
        # Each Postgres analysis holds one pooled connection (advisory lock) for its whole run;
        # keep one connection free so concurrent analyses cannot exhaust the pool.
        pool_size = int(getattr(database.engine.pool, "size", lambda: 5)())
        self._slots = asyncio.Semaphore(max(1, pool_size - 1) if database.is_postgres() else 1024)
        self._states: OrderedDict[str, ProjectState] = OrderedDict()
        self._pool = ThreadPoolExecutor(max_workers=PARSE_THREADS, thread_name_prefix="axiom-parse")
        self._vec_cache: dict[str, tuple[np.ndarray, str]] = (
            {}
        )  # content_hash -> (f32 vec, provider)
        # vectors the current space lacks are filled in the background, one task per project
        self._backfills: dict[str, asyncio.Task[None]] = {}
        # project -> function id -> content hash of its newest version ('' once removed): a slow
        # backfill must never overwrite a newer vector. Guarded, as writes happen on threads.
        self._latest: dict[str, dict[str, str]] = {}
        self._deleted: set[str] = set()
        self._write_guard = threading.Lock()
        self._warned_uncalibrated: set[str] = set()

    # ── state access ────────────────────────────────────
    def get_graph(self, project_id: str) -> IntentGraph | None:
        """Cached graph only (no DB access); prefer ensure_graph."""
        st = self._states.get(project_id)
        return st.graph if st else None

    def _evict(self, keep: str) -> None:
        """LRU-evict idle projects beyond MAX_PROJECTS (never one whose lock is held)."""
        for pid in list(self._states):
            if len(self._states) <= MAX_PROJECTS:
                break
            if pid != keep and not self._states[pid].lock.locked():
                del self._states[pid]

    async def _state(self, project_id: str, *, allow_fresh: bool = False) -> ProjectState:
        """Cached state, else loaded from the DB.

        Raises GraphLoadError if a snapshot can't be read, unless ``allow_fresh``
        (full scans replace everything anyway). A failed load is never cached.
        """
        st = self._states.get(project_id)
        if st is not None:
            self._states.move_to_end(project_id)
            return st
        loop = asyncio.get_running_loop()
        st = ProjectState()
        try:
            loaded = await graph_store.load(project_id, strict=True)
            if loaded:
                st = await loop.run_in_executor(None, ProjectState.from_dict, loaded)
        except (graph_store.GraphLoadError, KeyError, TypeError, ValueError) as exc:
            if not allow_fresh:
                raise graph_store.GraphLoadError(
                    f"stored state for {project_id} unreadable ({exc}); run a full analysis"
                ) from exc
            stored = await graph_store.db_version(project_id) or 0
            st = ProjectState(version=stored, persisted=stored)
        existing = self._states.get(project_id)  # raced with another loader
        if existing is not None:
            return existing
        self._states[project_id] = st
        self._evict(project_id)
        return st

    async def _refresh(self, project_id: str, st: ProjectState, *, force: bool = False) -> None:
        """Reload ``st`` in place if the stored snapshot is newer (or ``force``).

        Costs one ``SELECT version`` when nothing changed. Never loses another replica's work.
        """
        stored = await graph_store.db_version(project_id)
        if not force and (stored is None or stored <= st.persisted):
            return
        loaded = await graph_store.load(project_id, strict=True)
        if loaded is None:
            fresh = ProjectState()
        else:
            fresh = await asyncio.get_running_loop().run_in_executor(
                None, ProjectState.from_dict, loaded
            )
        if not force and st.persisted >= fresh.version:
            return  # an analysis saved something newer while we were loading
        st.files, st.hashes, st.graph = fresh.files, fresh.hashes, fresh.graph
        st.version = st.persisted = fresh.version

    async def ensure_functions(self, project_id: str) -> list[ParsedFunction] | None:
        """Parsed functions behind the current graph (loads the snapshot if needed)."""
        if await self.ensure_graph(project_id) is None:
            return None
        st = self._states.get(project_id)
        return st.functions() if st is not None else None

    async def ensure_snapshot(
        self, project_id: str
    ) -> tuple[IntentGraph, list[ParsedFunction]] | None:
        """Graph and functions from ONE state read, so they always belong together."""
        graph = await self.ensure_graph(project_id)
        st = self._states.get(project_id)
        if graph is None or st is None or st.graph is None:
            return None
        return st.graph, st.functions()

    async def ensure_graph(self, project_id: str) -> IntentGraph | None:
        """Graph from memory, else the DB snapshot, else None (also None if unreadable)."""
        try:
            st = await self._state(project_id)
            if not st.lock.locked():  # a running analysis refreshes itself
                await self._refresh(project_id, st)
            return st.graph
        except (graph_store.GraphLoadError, KeyError, TypeError, ValueError) as exc:
            logger.warning("ensure_graph(%s): %s", project_id, exc)
            return None

    async def drop_project(self, project_id: str) -> None:
        """Evict caches, vectors and snapshot for a deleted project (waits for analyses)."""
        st = self._states.get(project_id)
        if st is not None:
            async with st.lock:
                st.dropped = True
                self._states.pop(project_id, None)
                await self._purge(project_id)
        else:
            await self._purge(project_id)

    async def _purge(self, project_id: str) -> None:
        loop = asyncio.get_running_loop()
        if task := self._backfills.pop(project_id, None):
            task.cancel()

        def delete_vectors() -> None:
            with self._write_guard:  # a write already on a thread cannot land afterwards
                self._deleted.add(project_id)
                self._latest.pop(project_id, None)
                self.store.delete_project(project_id)

        await loop.run_in_executor(None, delete_vectors)
        await graph_store.delete(project_id)

    # ── analysis ────────────────────────────────────────
    def _parse_one(
        self, path: str, project: ProjectDir | None = None
    ) -> tuple[str, str, list[ParsedFunction]] | None:
        """Read + hash + parse one file in a worker thread; None if that failed.

        The read is confined to `project` (the file's own directory when there is no project root).
        """
        try:
            if project:
                raw = project.read(os.path.relpath(path, project.root), MAX_FILE_BYTES)
            else:
                folder, name = os.path.split(path)
                raw = read_beneath(folder, name, MAX_FILE_BYTES)
        except OSError as exc:
            if exc.errno == errno.EFBIG:  # an oversized file has no functions
                return path, "too-large", []
            logger.warning("Cannot read %s: %s", path, exc)
            return None
        digest = hashlib.sha256(self._rules + raw).hexdigest()
        try:
            fns = self.parser.parse_file(path, raw.decode("utf-8", errors="replace"))
        except ParseError as exc:  # keep the previous functions and retry next run
            logger.warning("parse failed for %s: %s", path, exc)
            return None
        return path, digest, fns

    def _supersede(self, project_id: str, changed: list[ParsedFunction], gone: set[str]) -> None:
        """Forget the vectors of edited and removed functions. Blocking."""
        with self._write_guard:
            latest = self._latest.setdefault(project_id, {})
            latest.update({i: "" for i in gone})
            latest.update({f.id: f.content_hash for f in changed})
            self.store.delete_functions(project_id, [*gone, *(f.id for f in changed)])

    def _write_vector(
        self, project_id: str, fn: ParsedFunction, vec: list[float], provider: str
    ) -> None:
        """Store one vector unless the function or project has moved on. Blocking."""
        meta = {**fn.to_dict(), "lines": fn.end_line - fn.start_line + 1}
        with self._write_guard:
            latest = self._latest.get(project_id, {}).get(fn.id, fn.content_hash)
            if project_id not in self._deleted and latest == fn.content_hash:
                self.store.upsert(project_id, fn.id, vec, meta, provider)

    async def _embed_functions(
        self,
        project_id: str,
        fns: list[ParsedFunction],
        job_id: str,
        st: ProjectState,
        *,
        progress: bool = True,
    ) -> None:
        """Embed + upsert vectors; never raises (embedding is best-effort)."""
        loop = asyncio.get_running_loop()
        sem = asyncio.Semaphore(EMBED_CONCURRENCY)
        done = 0

        async def one(fn: ParsedFunction) -> None:
            nonlocal done
            try:
                cached = self._vec_cache.get(fn.content_hash)
                if cached is None or cached[1] != self.embedder.tag:
                    async with sem:
                        raw, tag = await self.embedder.embed_with_source(
                            self.embedder.build_input(fn)
                        )
                    if len(self._vec_cache) >= VEC_CACHE_MAX:
                        self._vec_cache.pop(next(iter(self._vec_cache)))
                    cached = (np.asarray(raw, dtype=np.float32), tag)
                    # an outage's hash vector must not stick once the provider is back
                    if tag == self.embedder.tag or tag != FALLBACK_TAG:
                        self._vec_cache[fn.content_hash] = cached
                if st.dropped:
                    return
                vec, provider = cached
                await loop.run_in_executor(
                    None, self._write_vector, project_id, fn, vec.tolist(), provider
                )
            except Exception as exc:  # noqa: BLE001 - embedding must not fail the analysis
                logger.warning("Embedding failed for %s: %s", fn.id, exc)
            finally:
                done += 1
                if progress and (done % 25 == 0 or done == len(fns)):
                    await manager.broadcast(
                        project_id,
                        {
                            "type": "analysis_progress",
                            "job_id": job_id,
                            "stage": "embed",
                            "done": done,
                            "total": len(fns),
                        },
                    )

        await asyncio.gather(*(one(f) for f in fns))

    async def _unindexed(
        self, project_id: str, files: dict[str, list[ParsedFunction]]
    ) -> list[ParsedFunction]:
        """Functions with no usable vector: none of the model's size in the configured space, or,
        while the provider is down, none at all (model switch, lost store, outage)."""
        loop = asyncio.get_running_loop()
        functions = [f for fns in files.values() for f in fns]
        if not functions:
            return []
        vector, used = await self.embedder.embed_query("probe")  # never cached
        have = await loop.run_in_executor(
            None, self.store.indexed_ids, project_id, used, len(vector)
        )
        if used != self.embedder.tag:  # hash vectors stand in until the provider is back
            have |= await loop.run_in_executor(
                None, self.store.indexed_ids, project_id, self.embedder.tag
            )
        return [f for f in functions if f.id not in have]

    def _schedule_backfill(self, project_id: str) -> None:
        """Fill missing vectors after the analysis; holds no project lock while embedding."""
        running = self._backfills.get(project_id)
        if running is None or running.done():
            self._backfills[project_id] = asyncio.create_task(self._backfill(project_id))

    async def _backfill(self, project_id: str) -> None:
        start = time.perf_counter()
        try:
            st = self._states.get(project_id)
            if st is None or st.dropped:
                return
            missing = await self._unindexed(project_id, st.files)
            if not missing:
                return
            logger.info("Indexing %d functions of %s for search", len(missing), project_id)
            await self._embed_functions(project_id, missing, "", st, progress=False)
            if get_settings().semantic_edges and self.embedder.tag != FALLBACK_TAG:
                await self._refresh_similar(project_id, st, {f.id for f in missing}, start)
        except Exception:  # noqa: BLE001 - nothing awaits this task: report, never lose it
            logger.exception("Background indexing failed for %s", project_id)

    async def _refresh_similar(
        self, project_id: str, st: ProjectState, added: set[str], start: float
    ) -> None:
        """Publish a graph version whose SIMILAR edges include the newly indexed functions."""
        loop = asyncio.get_running_loop()
        async with st.lock, self._slots, database.project_lock(project_id):
            await self._refresh(project_id, st)
            old = st.graph
            now = await loop.run_in_executor(
                None, self.store.indexed_ids, project_id, self.embedder.tag
            )
            if st.dropped or old is None or not added & now:
                return
            similar = await loop.run_in_executor(
                None, self._semantic_edges, st.functions(), old, project_id
            )
            edges = [e for e in old.edges if e.type != SEMANTICALLY_SIMILAR] + similar
            st.graph = IntentGraph(nodes=old.nodes, edges=edges)
            st.version += 1
            st.graph.version = st.version
            try:
                await self._persist(project_id, st, st.graph)
            except graph_store.VersionConflict:
                logger.info("%s was re-analyzed meanwhile; its edges are newer", project_id)
                await self._refresh(project_id, st, force=True)
                return
            await self._health_update(project_id, st, st.functions(), "", [], start)

    async def _persist(self, project_id: str, st: ProjectState, graph: IntentGraph) -> None:
        """Save the snapshot and its health point."""
        loop = asyncio.get_running_loop()
        payload = await loop.run_in_executor(None, lambda: graph_store.encode(st.to_dict()))
        saved = await graph_store.save(
            project_id,
            payload,
            st.version,
            len(graph.nodes),
            len(graph.edges),
            self.gnn.codebase_health(graph),
            bands=graph_store.risk_bands(n.risk_score for n in prod_nodes(graph)),
            expected_version=st.persisted,
        )
        if saved:
            st.persisted = st.version

    async def _health_update(
        self,
        project_id: str,
        st: ProjectState,
        functions: list[ParsedFunction],
        job_id: str,
        failed: list[str],
        start: float,
    ) -> None:
        graph = st.graph
        assert graph is not None
        await manager.broadcast(
            project_id,
            {
                "type": "health_update",
                "job_id": job_id,
                "failed_files": failed,
                "score": self.gnn.codebase_health(graph),
                "functions": len(functions),
                "edges": len(graph.edges),
                "elapsed_ms": int((time.perf_counter() - start) * 1000),
                "version": st.version,
            },
        )

    async def aclose(self) -> None:
        """Stop background indexing (server shutdown)."""
        tasks = list(self._backfills.values())
        self._backfills.clear()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def analyze_paths(
        self,
        project_id: str,
        paths: list[str],
        *,
        root: str | None = None,
        full: bool = False,
        job_id: str | None = None,
        failed: list[str] | None = None,
    ) -> tuple[IntentGraph, list[ParsedFunction]]:
        """Parse/embed/score paths and merge them into the project's graph.

        ``full=True`` replaces the whole function set; otherwise only the given
        files are replaced (a missing path removes its functions). Files that could not be read
        or parsed keep their previous functions and are appended to `failed` (root-relative).
        """
        job_id = job_id or uuid.uuid4().hex
        failed = [] if failed is None else failed
        try:
            st = await self._state(project_id, allow_fresh=full)
        except graph_store.GraphLoadError as exc:
            logger.error("Analysis %s refused for %s: %s", job_id, project_id, exc)
            await manager.broadcast(
                project_id, {"type": "analysis_failed", "job_id": job_id, "error": str(exc)}
            )
            raise
        async with st.lock, self._slots, database.project_lock(project_id):
            start = time.perf_counter()
            logger.info(
                "Analysis %s started for %s (%d files, full=%s)",
                job_id,
                project_id,
                len(paths),
                full,
            )
            await manager.broadcast(
                project_id,
                {"type": "analysis_started", "job_id": job_id, "files": len(paths), "full": full},
            )
            try:
                try:
                    await self._refresh(project_id, st)
                    result = await self._run(
                        project_id, st, paths, root, full, job_id, start, failed
                    )
                except graph_store.VersionConflict:
                    logger.warning(
                        "Analysis %s: concurrent save for %s, retrying", job_id, project_id
                    )
                    await self._refresh(project_id, st, force=True)
                    result = await self._run(
                        project_id, st, paths, root, full, job_id, start, failed
                    )
            except graph_store.VersionConflict as exc:
                logger.error("Analysis %s lost a save race twice for %s", job_id, project_id)
                err = RuntimeError("concurrent update conflict; retry the analysis")
                await manager.broadcast(
                    project_id, {"type": "analysis_failed", "job_id": job_id, "error": str(err)}
                )
                raise err from exc
            except Exception as exc:
                logger.exception("Analysis %s failed for %s", job_id, project_id)
                await manager.broadcast(
                    project_id, {"type": "analysis_failed", "job_id": job_id, "error": str(exc)}
                )
                raise
            logger.info(
                "Analysis %s finished for %s in %.0f ms",
                job_id,
                project_id,
                (time.perf_counter() - start) * 1000,
            )
            self._schedule_backfill(project_id)  # starts once this job has let go of its locks
            return result

    async def _run(
        self,
        project_id: str,
        st: ProjectState,
        paths: list[str],
        root: str | None,
        full: bool,
        job_id: str,
        start: float,
        failed: list[str],
    ) -> tuple[IntentGraph, list[ParsedFunction]]:
        loop = asyncio.get_running_loop()
        abs_paths = list(dict.fromkeys(os.path.abspath(p) for p in paths))  # noqa: ASYNC240

        # 1) Parse changed files concurrently.
        existing = await loop.run_in_executor(
            None, lambda: [p for p in abs_paths if os.path.isfile(p)]
        )
        removed = [p for p in abs_paths if p not in set(existing)]
        parsed: list[tuple[str, str, list[ParsedFunction]] | None] = [None] * len(existing)
        try:  # one handle per job; it closes when the last parse thread lets go of it
            project = await loop.run_in_executor(None, ProjectDir, root) if root else None
        except OSError as exc:  # nothing is read: every file counts as failed
            logger.warning("Cannot open project root %s: %s", root, exc)
        else:
            parsed = await asyncio.gather(
                *(loop.run_in_executor(self._pool, self._parse_one, p, project) for p in existing)
            )
            del project
        base = root.rstrip(os.sep) + os.sep if root else ""
        failed[:] = [  # reset: a version-conflict retry runs this again
            p.removeprefix(base) for p, item in zip(existing, parsed, strict=True) if item is None
        ]
        await manager.broadcast(
            project_id,
            {
                "type": "analysis_progress",
                "job_id": job_id,
                "failed_files": failed,
                "stage": "parse",
                "done": len(existing),
                "total": len(existing),
            },
        )
        changed: list[ParsedFunction] = []
        dirty = False
        new_files = {} if full else dict(st.files)
        new_hashes = {} if full else dict(st.hashes)
        if full:
            for p in existing:  # reuse unchanged files' functions (and vectors)
                if p in st.files:
                    new_files[p], new_hashes[p] = st.files[p], st.hashes.get(p, "")
            dirty = set(st.files) != set(existing)
        for p in removed:
            if p in new_files:
                dirty = True
            new_files.pop(p, None)
            new_hashes.pop(p, None)
        for item, p in zip(parsed, existing, strict=True):
            if item is None:  # unreadable or unparsable: keep whatever we had
                continue
            _, digest, fns = item
            if new_hashes.get(p) == digest and p in new_files:
                continue
            new_files[p], new_hashes[p] = fns, digest
            changed.extend(fns)
            dirty = True

        gone_ids = {f.id for p, fns in st.files.items() for f in fns} - {
            f.id for fns in new_files.values() for f in fns
        }

        # 2) Embed what changed, plus what the current vector space lacks (best-effort).
        if (changed or gone_ids) and not st.dropped:  # no stale vector may outlive an edit
            await loop.run_in_executor(None, self._supersede, project_id, changed, gone_ids)
        if changed:
            await self._embed_functions(project_id, changed, job_id, st)

        # 3) Rebuild the graph from the union, fusing runtime features.
        functions = [fn for fns in new_files.values() for fn in fns]
        runtime = await self.tracer.summarize()
        mapped = self._map_runtime(functions, runtime, Path(root).name if root else None)
        runtime_sig = _runtime_sig(mapped)
        # New runtime data (eBPF) also rebuilds the graph, not only changed files.
        if dirty or st.graph is None or (mapped and runtime_sig != st.runtime_sig):
            st.runtime_sig = runtime_sig
            prefix = (root or "").rstrip("/") + "/"
            # Paths outside the root are never tests (a parent `tests` dir must not hide secrets).
            is_test = (
                (lambda p: p.startswith(prefix) and is_test_path(p[len(prefix) :]))
                if root
                else None
            )
            graph = await loop.run_in_executor(
                None, functools.partial(self.gnn.build_graph, functions, mapped, is_test=is_test)
            )
            if get_settings().semantic_edges:
                graph.edges += await loop.run_in_executor(
                    None, self._semantic_edges, functions, graph, project_id
                )
            graph.edges += runtime_edges(mapped)
            st.files, st.hashes, st.graph = new_files, new_hashes, graph
            st.version += 1
            graph.version = st.version
            await manager.broadcast(
                project_id,
                {
                    "type": "analysis_progress",
                    "job_id": job_id,
                    "stage": "graph",
                    "done": 1,
                    "total": 1,
                },
            )
            if not st.dropped:
                await self._persist(project_id, st, graph)
            await manager.broadcast(
                project_id,
                {
                    "type": "analysis_progress",
                    "job_id": job_id,
                    "stage": "persist",
                    "done": 1,
                    "total": 1,
                },
            )
        graph = st.graph
        assert graph is not None
        if root and not st.dropped:  # ready before anyone asks; runs on its own thread
            insight_cache.of(graph, functions, root).warm(
                lambda: self._states.get(project_id) is st and st.graph is graph
            )
        await self._health_update(project_id, st, functions, job_id, failed, start)
        return graph, functions

    async def analyze_function(
        self, project_id: str, function_id: str, include_guessed: bool = False
    ) -> dict[str, Any]:
        """Blast radius for one function; KeyError if no graph or unknown function."""
        start = time.perf_counter()
        graph = await self.ensure_graph(project_id)
        if graph is None:
            raise KeyError(f"no graph for project {project_id}")
        if function_id not in graph.nodes:
            raise KeyError(function_id)
        loop = asyncio.get_running_loop()
        predict = functools.partial(
            self.predictor.predict_blast_radius, include_guessed=include_guessed
        )
        blast = await loop.run_in_executor(None, predict, graph, function_id)
        node = graph.nodes[function_id]
        result = {
            "function_id": function_id,
            "function_name": node.label,
            "risk_score": node.risk_score,
            "blast_radius": blast,
            "analysis_time_ms": int((time.perf_counter() - start) * 1000),
        }
        await manager.broadcast(
            project_id, {"type": "blast_radius", "target": function_id, "results": blast}
        )
        return result

    def _semantic_edges(
        self, functions: list[ParsedFunction], graph: IntentGraph, project_id: str = ""
    ) -> list[GraphEdge]:
        """SEMANTICALLY_SIMILAR edges, one group per (provider tag, vector size).

        Hash-fallback vectors are skipped (they only reflect shared identifiers). Cache misses
        are filled from the vector store, so a restart does not drop the edges.
        """
        todo = [fn for fn in functions if fn.id in graph.nodes]
        miss = [fn for fn in todo if fn.content_hash not in self._vec_cache]
        if miss:
            stored = self.store.get_many(project_id, [fn.id for fn in miss])
            for fn in miss:
                if fn.id in stored and len(self._vec_cache) < VEC_CACHE_MAX:
                    self._vec_cache[fn.content_hash] = stored[fn.id]
        groups: dict[tuple[str, int], tuple[list[str], list[np.ndarray]]] = {}
        for fn in todo:
            hit = self._vec_cache.get(fn.content_hash)
            if hit is None or hit[1] == FALLBACK_TAG:
                continue
            ids, vecs = groups.setdefault((hit[1], len(hit[0])), ([], []))
            ids.append(fn.id)
            vecs.append(hit[0])
        threshold = self.embedder.similar_threshold
        if groups and threshold is None and self.embedder.tag not in self._warned_uncalibrated:
            self._warned_uncalibrated.add(self.embedder.tag)
            logger.warning(
                "No calibrated similarity threshold for this embedding model; "
                "SIMILAR edges are each function's nearest neighbours, however distant"
            )
        return [
            e
            for ids, vecs in groups.values()
            for e in semantic_edges(ids, np.stack(vecs), threshold)
        ]

    @staticmethod
    def _map_runtime(
        functions: list[ParsedFunction],
        runtime_by_comm: dict[str, dict[str, Any]],
        project_name: str | None = None,
    ) -> dict[str, dict[str, Any]]:
        """EXPERIMENTAL coarse comm->function attribution.

        A process's runtime features go to functions whose file stem equals the
        process ``comm`` exactly (comm is truncated to 15 chars by the kernel), or
        to every function when ``comm`` equals the project name. No substring
        matching; real attribution needs stack/DWARF resolution.
        """
        if not runtime_by_comm:
            return {}
        mapping: dict[str, dict[str, Any]] = {}
        order = {comm: i for i, comm in enumerate(runtime_by_comm) if comm}
        proj = (project_name or "")[:15]
        proj_hit = proj if proj in order else None
        for fn in functions:
            stem = Path(fn.file_path).stem[:15]
            hit = stem if stem in order else None
            if proj_hit and (hit is None or order[proj_hit] > order[hit]):
                hit = proj_hit  # later runtime entry wins, as in the original scan
            if hit is not None:
                mapping[fn.id] = runtime_by_comm[hit]
        return mapping

    # ── file discovery ──────────────────────────────────
    @staticmethod
    def collect_source_files(root: str, languages: list[str] | None = None) -> list[str]:
        """Walk a project root for supported source files (see ast_service.collect_source_files)."""
        return collect_source_files(root, languages, canonical_root=True)


_worker: AnalysisWorker | None = None


def get_worker() -> AnalysisWorker:
    """Process-wide AnalysisWorker singleton."""
    global _worker
    if _worker is None:
        _worker = AnalysisWorker()
    return _worker
