"""Per-function cache of the call resolver's links: a repeat run resolves only what changed."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import zlib
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from axiom.services.ast_service import ParsedFunction
from axiom.services.scan_cache import rules_hash

logger = logging.getLogger(__name__)

# one function's link calls: [[callee ids, confidence, edge type, weight], ...]
Links = list[list[Any]]


class ResolveCache:
    """A function's links are reused while the project's definitions are unchanged and so is
    every body that was read to resolve it, its own included.

    The definitions (names, classes, bases, imports, decorators, module variables) name the
    entry: they decide what any lookup finds, so a change to one resolves everything again.
    """

    def __init__(self, cache_dir: Path, functions: Sequence[ParsedFunction]) -> None:
        symbols: list[Any] = []
        files: set[str] = set()
        for f in functions:
            if f.file_path not in files:
                files.add(f.file_path)
                symbols.append((f.file_path, f.imports, f.bare_classes, f.module_vars))
            symbols.append((f.id, f.qualified_name, f.class_name, f.class_bases, f.decorators))
        self.hashes = {f.id: f.content_hash for f in functions}
        key = _sha(rules_hash() + json.dumps(symbols, sort_keys=True))
        self.path = cache_dir / key[:2] / key
        stored: dict[str, Any] = {"hashes": {}, "links": {}, "deps": {}}
        try:
            stored = json.loads(zlib.decompress(self.path.read_bytes()))
            os.utime(self.path)
        except (OSError, zlib.error, ValueError):
            pass  # missing or corrupt: resolve everything
        changed = {i for i, h in self.hashes.items() if stored["hashes"].get(i) != h}
        self.links: dict[str, list[Links]] = stored["links"]
        self.deps: dict[str, list[str]] = stored["deps"]
        self.stale = changed | {i for i, deps in self.deps.items() if not changed.isdisjoint(deps)}
        for i in self.stale:
            self.links.pop(i, None)
            self.deps.pop(i, None)

    def get(self, f: ParsedFunction, phase: int) -> Links | None:
        """The stored links of `f` for this pass, None when it must be resolved again."""
        if f.id in self.stale:
            return None
        links = self.links.get(f.id)
        return [] if links is None else links[phase]

    def put(self, f: ParsedFunction, phase: int, links: Links) -> None:
        if links:
            self.links.setdefault(f.id, [[], []])[phase] = links

    def save(self, reads: dict[str, set[str]]) -> None:
        """Store what was resolved again. `reads` is the resolver's dependency graph: from
        `L<function id>` (its links) through memoised facts to the function ids read."""
        if not self.stale:
            return
        for i in self.stale:
            seen: set[str] = set()
            todo = [f"L{i}"]
            while todo:
                new = reads.get(todo.pop(), set()) - seen
                seen |= new
                todo += new
            if deps := [n for n in seen if n != i and n in self.hashes]:
                self.deps[i] = deps
        blob = {"hashes": self.hashes, "links": self.links, "deps": self.deps}
        tmp = self.path.with_name(f"{self.path.name}.{os.getpid()}.tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_bytes(zlib.compress(json.dumps(blob).encode(), 1))
            os.replace(tmp, self.path)
        except OSError as exc:
            logger.warning("cache write failed: %s", exc)
            tmp.unlink(missing_ok=True)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()
