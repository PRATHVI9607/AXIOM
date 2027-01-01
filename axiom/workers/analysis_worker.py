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
from collections import Counter, OrderedDict
from collections.abc import Coroutine, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from axiom.cli import is_test_path
from axiom.core import database
from axiom.core.safe_open import ProjectDir, read_beneath
from axiom.core.websocket import manager
from axiom.services import graph_store, insight_cache, recorded_calls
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
    BuildMemo,
    GNNEngine,
    IntentGraph,
    get_gnn,
    prod_nodes,
)
from axiom.services.predict_service import get_predictor
from axiom.services.scan_cache import rules_hash
from axiom.services.vector_store import get_vector_store

logger = logging.getLogger(__name__)

EMBED_CONCURRENCY = 8
PARSE_THREADS = 8
VEC_CACHE_MAX = 20_000
MAX_PROJECTS = 32
PERSIST_DELAY = 10.0  # seconds without a save before the snapshot is written
PERSIST_MAX_DELAY = 60.0  # ... and the most a stream of saves can postpone it
BLAST_NAMES = 3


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
    # in-memory only, for incremental builds
    memo: BuildMemo = field(default_factory=BuildMemo)
    saving: asyncio.Lock = field(default_factory=asyncio.Lock)  # a snapshot write is in flight
    # path -> (its functions, their callers, their JSON): unchanged files are not re-serialized
    fragments: dict[str, tuple[list[ParsedFunction], list[list[str]], str]] = field(
        default_factory=dict
    )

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

    def encode(self) -> bytes:
        """`graph_store.encode(self.to_dict())`, serializing only the files that changed."""
        parts = []
        cached: dict[str, tuple[list[ParsedFunction], list[list[str]], str]] = {}
        for path, fns in self.files.items():
            callers = [f.called_by for f in fns]
            hit = self.fragments.get(path)
            if hit is None or hit[0] is not fns or hit[1] != callers:
                hit = (fns, callers, graph_store.dumps([f.to_dict() for f in fns]))
            cached[path] = hit
            parts.append(f"{graph_store.dumps(path)}:{hit[2]}")
        self.fragments.clear()
        self.fragments.update(cached)
        graph = self.graph.to_dict() if self.graph else None
        return graph_store.compress(
            f'{{"version":{self.version},"hashes":{graph_store.dumps(self.hashes)},'
            f'"files":{{{",".join(parts)}}},"graph":{graph_store.dumps(graph)}}}'
        )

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


def split_existing(paths: list[str]) -> tuple[list[str], list[str]]:
    """`paths` as (files that exist, the others), each in order."""
    existing: list[str] = []
    removed: list[str] = []
    for p in paths:
        (existing if os.path.isfile(p) else removed).append(p)
    return existing, removed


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
        self._writers: Counter[str] = Counter()  # jobs that may still write a project's vectors
        self._write_guard = threading.Lock()
        # saves not yet written: project -> (paths, root, time of the first one)
        self._unsaved: dict[str, tuple[set[str], str | None, float]] = {}
        self._timers: dict[str, asyncio.TimerHandle] = {}
        self._tasks: set[asyncio.Task[None]] = set()  # post-save embedding and persisting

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
            busy = self._states[pid].lock.locked() or pid in self._unsaved
            if pid != keep and not busy:
                del self._states[pid]
                if task := self._backfills.pop(pid, None):
                    task.cancel()

    @contextmanager
    def _writing(self, project_id: str) -> Iterator[None]:
        """Keep the project's ``_latest`` guard while this job may still write vectors.

        Once none can, no write is left to hold back, so the guard is dropped.
        """
        self._writers[project_id] += 1
        try:
            yield
        finally:
            self._release(project_id)

    def _release(self, project_id: str) -> None:
        self._writers[project_id] -= 1
        if not self._writers[project_id]:
            del self._writers[project_id]
            self._latest.pop(project_id, None)  # atomic: never wait for a thread here
            self._deleted.discard(project_id)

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
        if not force and st.saving.locked():  # our own write is landing: nothing newer
            return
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
        if timer := self._timers.pop(project_id, None):
            timer.cancel()
        self._unsaved.pop(project_id, None)

        def delete_vectors() -> None:
            with self._write_guard:  # a write already on a thread cannot land afterwards
                self._deleted.add(project_id)
                self._latest.pop(project_id, None)
                self.store.delete_project(project_id)

        await loop.run_in_executor(None, delete_vectors)
        if not self._writers[project_id]:  # nothing left that could write it back
            self._deleted.discard(project_id)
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
                write = loop.run_in_executor(
                    None, self._write_vector, project_id, fn, vec.tolist(), provider
                )
                # the thread outlives a cancelled job: it stays a writer until it is done
                self._writers[project_id] += 1
                write.add_done_callback(lambda _: self._release(project_id))
                await asyncio.shield(write)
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
        current = {f.id: f.content_hash for f in functions}

        async def indexed(tag: str, dim: int | None) -> set[str]:
            return await loop.run_in_executor(
                None, self.store.indexed_ids, project_id, tag, dim, current
            )

        dim = self.embedder.dim
        if current.keys() <= await indexed(self.embedder.tag, dim) and dim is not None:
            return []
        vector, used = await self.embedder.embed_query("probe")  # never cached
        if used == self.embedder.tag:
            have = await indexed(used, len(vector))
        else:  # hash vectors stand in until the provider is back
            have = await indexed(used, len(vector)) | await indexed(self.embedder.tag, None)
        return [f for f in functions if f.id not in have]

    def _schedule_backfill(self, project_id: str) -> None:
        """Fill missing vectors after the analysis; holds no project lock while embedding."""
        running = self._backfills.get(project_id)
        if running is None or running.done():
            self._backfills[project_id] = asyncio.create_task(self._backfill(project_id))

    async def _backfill(self, project_id: str) -> None:
        try:
            st = self._states.get(project_id)
            if st is None or st.dropped:
                return
            with self._writing(project_id):  # from the snapshot of st.files to the last write
                missing = await self._unindexed(project_id, st.files)
                if not missing:
                    return
                logger.info("Indexing %d functions of %s for search", len(missing), project_id)
                await self._embed_functions(project_id, missing, "", st, progress=False)
        except Exception:  # noqa: BLE001 - nothing awaits this task: report, never lose it
            logger.exception("Background indexing failed for %s", project_id)

    async def _persist(self, project_id: str, st: ProjectState) -> None:
        """Save the snapshot and its health point, unless that version is already stored."""
        loop = asyncio.get_running_loop()
        async with st.saving:
            graph, version = st.graph, st.version
            if graph is None or version <= st.persisted:
                return
            # builds replace these and never edit them, so they can be encoded off the lock
            view = ProjectState(files=st.files, hashes=st.hashes, graph=graph, version=version)
            view.fragments = st.fragments  # only ever used under `saving`
            payload = await loop.run_in_executor(None, view.encode)
            saved = await graph_store.save(
                project_id,
                payload,
                version,
                len(graph.nodes),
                len(graph.edges),
                self.gnn.codebase_health(graph),
                bands=graph_store.risk_bands(n.risk_score for n in prod_nodes(graph)),
                expected_version=st.persisted,
            )
            if saved:
                st.persisted = version

    def _spawn(self, work: Coroutine[Any, Any, None]) -> None:
        """Run `work` after the response; `aclose` waits for it."""
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _persist_later(self, project_id: str, paths: list[str], root: str | None) -> None:
        """Write the snapshot once saves pause: encoding it costs far more than one save."""
        loop = asyncio.get_running_loop()
        seen, _, since = self._unsaved.get(project_id, (set(), root, loop.time()))
        self._unsaved[project_id] = (seen | set(paths), root, since)
        if timer := self._timers.pop(project_id, None):
            timer.cancel()
        delay = max(0.0, min(PERSIST_DELAY, since + PERSIST_MAX_DELAY - loop.time()))
        self._timers[project_id] = loop.call_later(
            delay, lambda: self._spawn(self.flush(project_id))
        )

    async def flush(self, project_id: str) -> None:
        """Write the snapshot that saves have left in memory."""
        if timer := self._timers.pop(project_id, None):
            timer.cancel()
        st = self._states.get(project_id)
        pending = self._unsaved.pop(project_id, None)
        if st is None or pending is None or st.dropped:
            return
        paths, root, _ = pending
        try:
            async with database.project_lock(project_id):
                await self._persist(project_id, st)
        except graph_store.VersionConflict:  # another replica won: redo our files on top of it
            logger.warning("Concurrent save for %s, re-analyzing", project_id)
            await self._refresh(project_id, st, force=True)
            await self.analyze_paths(project_id, sorted(paths), root=root)
        except Exception:  # noqa: BLE001 - nothing awaits this: report, never lose it
            logger.exception("Could not write the analysis of %s", project_id)

    async def _health_update(
        self,
        project_id: str,
        st: ProjectState,
        functions: list[ParsedFunction],
        job_id: str,
        failed: list[str],
        start: float,
        source: str,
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
                "source": source,
            },
        )

    async def aclose(self) -> None:
        """Write pending saves and stop background indexing (server shutdown)."""
        for project_id in list(self._unsaved):
            await self.flush(project_id)
        tasks = list(self._backfills.values())
        self._backfills.clear()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, *self._tasks, return_exceptions=True)

    async def analyze_paths(
        self,
        project_id: str,
        paths: list[str],
        *,
        root: str | None = None,
        full: bool = False,
        job_id: str | None = None,
        failed: list[str] | None = None,
        interactive: bool = False,
    ) -> tuple[IntentGraph, list[ParsedFunction]]:
        """Parse/embed/score paths and merge them into the project's graph.

        ``full=True`` replaces the whole function set; otherwise only the given
        files are replaced (a missing path removes its functions). Files that could not be read
        or parsed keep their previous functions and are appended to `failed` (root-relative).
        ``interactive`` (an editor save) returns once the graph is current and leaves
        embedding and persisting for afterwards.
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
                        project_id, st, paths, root, full, job_id, start, failed, interactive
                    )
                except graph_store.VersionConflict:
                    logger.warning(
                        "Analysis %s: concurrent save for %s, retrying", job_id, project_id
                    )
                    await self._refresh(project_id, st, force=True)
                    result = await self._run(
                        project_id, st, paths, root, full, job_id, start, failed, interactive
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
            if not interactive:  # a save embeds just its own functions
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
        interactive: bool,
    ) -> tuple[IntentGraph, list[ParsedFunction]]:
        loop = asyncio.get_running_loop()
        abs_paths = list(dict.fromkeys(os.path.abspath(p) for p in paths))  # noqa: ASYNC240

        # 1) Parse changed files concurrently.
        existing, removed = await loop.run_in_executor(None, split_existing, abs_paths)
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
        with self._writing(project_id):
            if (changed or gone_ids) and not st.dropped:  # no stale vector may outlive an edit
                await loop.run_in_executor(None, self._supersede, project_id, changed, gone_ids)
            if changed and interactive:
                self._writers[project_id] += 1  # until the task ends
                self._spawn(self._embed_saved(project_id, changed, job_id, st))
            elif changed:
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
            build = functools.partial(
                self.gnn.build_graph, functions, mapped, is_test=is_test, memo=st.memo
            )
            graph = await loop.run_in_executor(None, build)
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
            if interactive:
                self._persist_later(project_id, abs_paths, root)
            elif not st.dropped:
                await self._persist(project_id, st)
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
        if (
            root and not interactive and not st.dropped
        ):  # ready before anyone asks; runs on its own thread
            insight_cache.of(graph, functions, root).warm(
                lambda: self._states.get(project_id) is st and st.graph is graph
            )
        source = "save" if interactive else "analysis"
        await self._health_update(project_id, st, functions, job_id, failed, start, source)
        return graph, functions

    async def _embed_saved(
        self, project_id: str, fns: list[ParsedFunction], job_id: str, st: ProjectState
    ) -> None:
        try:
            await self._embed_functions(project_id, fns, job_id, st, progress=False)
        finally:
            self._release(project_id)

    async def analyze_save(
        self, project_id: str, path: str, root: str
    ) -> tuple[dict[str, Any], int]:
        """Re-analyze one saved file; (its diagnostics, the graph version they describe)."""
        before = await self.ensure_graph(project_id)
        st = self._states.get(project_id)
        path = os.path.abspath(path)  # noqa: ASYNC240
        bodies = {f.id: f.content_hash for f in st.files.get(path, [])} if st else {}
        failed: list[str] = []
        graph, functions = await self.analyze_paths(
            project_id, [path], root=root, failed=failed, interactive=True
        )
        loop = asyncio.get_running_loop()
        edited = {f.id for f in functions if f.file_path == path}
        edited -= {f.id for f in functions if bodies.get(f.id) == f.content_hash}
        await loop.run_in_executor(None, recorded_calls.attach, graph, functions, root)
        report = functools.partial(self._diagnostics, before, graph, path, edited)
        out = await loop.run_in_executor(None, report)
        out["failed"] = bool(failed)
        return out, graph.version

    def _diagnostics(
        self, before: IntentGraph | None, graph: IntentGraph, path: str, edited: set[str]
    ) -> dict[str, Any]:
        """Risk of each function in `path`, the callers at stake for the edited ones, and the
        other files whose risk moved."""
        old = before.nodes if before else {}
        functions: list[dict[str, Any]] = []
        moved: list[dict[str, Any]] = []
        for i, n in graph.nodes.items():
            was = old.get(i)
            if n.file_path != path:
                if was and was.risk_score != n.risk_score:
                    moved.append({"id": i, "file_path": n.file_path, "risk_score": n.risk_score})
                continue
            entry = {
                "id": i,
                "label": n.label,
                "start_line": n.start_line,
                "end_line": n.end_line,
                "risk_score": n.risk_score,
                "signals": n.features.get("signals", []),
                "affected": 0,
                "callers": [],
            }
            if i in edited:
                blast = self.predictor.predict_blast_radius(graph, i, top_k=BLAST_NAMES)
                entry["affected"] = self.predictor.affected(graph, i)
                entry["callers"] = [b["function_name"] for b in blast]
            functions.append(entry)
        return {"functions": functions, "risk_changes": moved}

    async def analyze_function(
        self,
        project_id: str,
        function_id: str,
        include_guessed: bool = False,
        root: str | None = None,
    ) -> dict[str, Any]:
        """Blast radius for one function; KeyError if no graph or unknown function."""
        start = time.perf_counter()
        snapshot = await self.ensure_snapshot(project_id)
        if snapshot is None:
            raise KeyError(f"no graph for project {project_id}")
        graph, functions = snapshot
        if function_id not in graph.nodes:
            raise KeyError(function_id)
        loop = asyncio.get_running_loop()
        if root:
            await loop.run_in_executor(None, recorded_calls.attach, graph, functions, root)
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
