"""Insight results of one graph: computed once, shared by every view, dropped with the graph."""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from functools import wraps
from itertools import islice
from pathlib import Path
from typing import Any, TypeVar, cast

from axiom.core.safe_open import read_beneath
from axiom.services import insights
from axiom.services.ast_service import EXT_TO_LANG, MAX_FILE_BYTES, ParsedFunction
from axiom.services.gnn_service import IntentGraph
from axiom.services.insights_view import present_clones, present_cycles, present_dead, present_paths

logger = logging.getLogger(__name__)

MAX_ENTRIES = 32  # per graph: the ~10 default results plus a few parameter variants
MAX_HOTSPOTS = 500
_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="axiom-insights")
_ATTACH = threading.Lock()
F = TypeVar("F", bound=Callable[..., Any])


def _once(method: F) -> F:
    """One computation per (method, arguments), however many threads and requests want it."""

    @wraps(method)
    def shared(self: GraphInsights, *args: Any) -> Any:
        key = (method.__name__, *args)
        with self._lock:
            slot = self._slots.get(key)
            owner = slot is None
            if slot is None:
                slot = self._slots[key] = Future()
                slot.set_running_or_notify_cancel()  # a caller that gives up cannot cancel it
                # running computations stay: evicting one would let a second copy start
                done = (k for k, s in self._slots.items() if s.done())
                for old in list(islice(done, max(0, len(self._slots) - MAX_ENTRIES))):
                    del self._slots[old]
            else:
                self._slots.move_to_end(key)
        if not owner:
            return slot.result()
        try:
            value = method(self, *args)
        except BaseException as exc:
            with self._lock:
                if self._slots.get(key) is slot:
                    del self._slots[key]  # the next request tries again
            slot.set_exception(exc)
            raise
        slot.set_result(value)
        return value

    return cast(F, shared)


def _unused_imports(root: str, functions: list[ParsedFunction]) -> list[dict[str, Any]]:
    """Unused imports of up to 2,000 Python files, read only from inside the project root."""
    base = Path(root).resolve()
    out: list[dict[str, Any]] = []
    paths = sorted({f.file_path for f in functions if f.language == "python"})
    for fp in paths[: insights.MAX_IMPORT_FILES]:
        try:
            candidate = Path(fp)
            path = (candidate if candidate.is_absolute() else base / candidate).resolve()
            if not path.is_relative_to(base) or path.suffix.lower() not in EXT_TO_LANG:
                continue
            raw = read_beneath(root, os.path.relpath(path, root), MAX_FILE_BYTES)
        except OSError:
            continue  # moved/unreadable: simply not analysed
        rel = path.relative_to(base).as_posix() if Path(fp).is_absolute() else fp
        out.extend(insights.unused_imports(raw.decode("utf-8", errors="replace"), "python", rel))
    return out


class GraphInsights:
    """Lazy, single-flight insight results for one graph and the functions behind it."""

    def __init__(self, graph: IntentGraph, functions: list[ParsedFunction], root: str) -> None:
        self.graph, self.functions, self.root = graph, functions, root
        self.stamp = (graph.version, graph.version_key)
        self._lock = threading.Lock()
        self._slots: OrderedDict[tuple[Any, ...], Future[Any]] = OrderedDict()
        self._warming = False

    @_once
    def dead(self) -> list[dict[str, Any]]:
        return insights.dead_code(self.graph, self.functions, root=self.root)

    @_once
    def deadcode(self) -> dict[str, Any]:
        dead = self.dead()
        return {
            "functions": present_dead(dead, self.functions),
            "unused_imports": _unused_imports(self.root, self.functions),
            "dead_files": insights.dead_files(self.graph, self.functions, dead, root=self.root),
        }

    @_once
    def cycles(self, level: str, include_guessed: bool) -> list[dict[str, Any]]:
        found = insights.cycles(self.graph, level=level, include_guessed=include_guessed)
        return present_cycles(found, level, self.root)

    @_once
    def hotspots(self, include_guessed: bool) -> list[dict[str, Any]]:
        """The longest list the API serves; a smaller `top` is its prefix."""
        rows = insights.hotspots(self.graph, top=MAX_HOTSPOTS, include_guessed=include_guessed)
        return present_paths(rows, self.root, "file_path")

    @_once
    def articulation(self, top: int, include_guessed: bool) -> list[dict[str, Any]]:
        rows = insights.articulation_points(self.graph, top=top, include_guessed=include_guessed)
        return present_paths(rows, self.root, "file_path")

    @_once
    def modules(self) -> dict[str, Any]:
        return insights.modules(self.graph, root=self.root, functions=self.functions)

    @_once
    def clone_groups(self, min_tokens: int) -> list[dict[str, Any]]:
        return insights.clones(self.functions, min_tokens=min_tokens)

    @_once
    def clones(self, min_tokens: int) -> list[dict[str, Any]]:
        return present_clones(self.clone_groups(min_tokens), self.functions, self.root)

    @_once
    def summary(self, include_guessed: bool) -> dict[str, Any]:
        dead = self.deadcode()
        hot = self.hotspots(include_guessed)
        return insights.summary_of(
            self.dead(),
            unused=len(dead["unused_imports"]),
            dead_files=len(dead["dead_files"]),
            cycles=self.cycles("file", include_guessed),
            clones=self.clone_groups(40),
            top_hotspot=hot[0] if hot else None,
            modules=self.modules(),
        )

    def peek(self, name: str, *args: Any) -> Any:
        """A finished result, else None. Never computes."""
        with self._lock:
            slot = self._slots.get((name, *args))
        return slot.result() if slot is not None and slot.done() else None

    async def get(self, name: str, *args: Any) -> Any:
        """The result of `name(*args)`, awaiting the computation already running if there is one."""
        with self._lock:
            slot = self._slots.get((name, *args))
        if slot is None:
            return await asyncio.get_running_loop().run_in_executor(
                None, getattr(self, name), *args
            )
        if slot.done():
            return slot.result()
        return await asyncio.shield(asyncio.wrap_future(slot))

    def warm(self, current: Callable[[], bool]) -> None:
        """Compute what the dashboard shows first, in the background, once per graph.

        Stops between steps when `current` says the graph was replaced or evicted.
        """
        with self._lock:
            if self._warming:
                return
            self._warming = True
        _POOL.submit(self._warm, current)

    def _warm(self, current: Callable[[], bool]) -> None:
        start = time.perf_counter()
        steps: list[tuple[str, tuple[Any, ...]]] = [  # cheap first
            ("cycles", ("file", False)),
            ("hotspots", (False,)),
            ("modules", ()),
            ("deadcode", ()),
            ("clones", (40,)),
            ("summary", (False,)),
        ]
        for name, args in steps:
            if not current() or not threading.main_thread().is_alive():
                return
            try:
                getattr(self, name)(*args)
            except Exception:  # noqa: BLE001 - background work; a request will retry and report
                logger.warning("Precomputing %s failed", name, exc_info=True)
        logger.info("Insights ready in %.1f s", time.perf_counter() - start)


def of(graph: IntentGraph, functions: list[ParsedFunction], root: str) -> GraphInsights:
    """The cache attached to `graph` (a new analysis makes a new graph, hence a new cache)."""
    with _ATTACH:
        cache = graph.insights
        if cache is None or cache.stamp != (graph.version, graph.version_key) or cache.root != root:
            cache = graph.insights = GraphInsights(graph, functions, root)
        return cast(GraphInsights, cache)
