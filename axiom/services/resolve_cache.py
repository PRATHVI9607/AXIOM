"""Per-function cache of the call resolver's links: a repeat run resolves only what changed."""

from __future__ import annotations

import hashlib
import json
import logging
import os
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from axiom.services.ast_service import ParsedFunction
from axiom.services.py_names import parameters
from axiom.services.scan_cache import rules_hash

logger = logging.getLogger(__name__)

# one function's link calls: [[callee ids, confidence, edge type, weight], ...]
Links = list[list[Any]]


class Keys(dict[Any, str]):
    """Lookup key -> the dependency-graph key of the name asked for, built once."""

    def __init__(self, prefix: str) -> None:
        super().__init__()
        self.prefix = prefix

    def __missing__(self, key: Any) -> str:
        name = key[-1].rpartition(".")[2] if type(key) is tuple else key
        out: str = self.prefix + name
        self[key] = out
        return out


class Tracked(dict[Any, Any]):
    """An index that records which names were looked up in it, found or not, in `owner.seen`."""

    def __init__(self, data: dict[Any, Any], owner: Any, keys: Keys) -> None:
        super().__init__(data)
        self.owner, self.keys_of = owner, keys

    def get(self, key: Any, default: Any = None) -> Any:
        self.owner.seen.add(self.keys_of[key])
        return dict.get(self, key, default)

    def __getitem__(self, key: Any) -> Any:
        self.owner.seen.add(self.keys_of[key])
        return dict.__getitem__(self, key)

    def __contains__(self, key: object) -> bool:
        self.owner.seen.add(self.keys_of[key])
        return dict.__contains__(self, key)


class TrackedSet(set[Any]):
    """The same for a set of names."""

    def __init__(self, data: set[Any], owner: Any, keys: Keys) -> None:
        super().__init__(data)
        self.owner, self.keys_of = owner, keys

    def __contains__(self, key: object) -> bool:
        self.owner.seen.add(self.keys_of[key])
        return set.__contains__(self, key)


class ResolveCache:
    """A function's links are reused while every body read to resolve it is unchanged and no
    name it looked up, found or not, has been defined, removed or redeclared.

    `graph` is what resolving depended on: from `L<function id>` (its links) through memoised
    facts to function ids (bodies) and looked-up keys: `?N name`, `?F file` (its imports and
    module variables), `?M segment` (which files exist).
    """

    def __init__(
        self,
        cache_dir: Path | None,
        functions: Sequence[ParsedFunction],
        memory: dict[str, Any] | None = None,
    ) -> None:
        """Entries live in `cache_dir`, or in the caller's `memory` dict, which `save` updates
        in place: a long-lived process then never re-reads or re-numbers the dependency graph."""
        self.memory = memory
        self.hashes = {f.id: f.content_hash for f in functions}
        self.symbols: dict[str, list[Any]] = {}
        self.files: dict[str, str] = {}
        for f in functions:
            if f.file_path not in self.files:
                decls = (f.imports, f.bare_classes, f.module_vars, f.value_refs)
                self.files[f.file_path] = json.dumps(decls, sort_keys=True)
            decl = (f.function_name, f.qualified_name, f.class_name, f.class_bases, f.decorators)
            takes = ",".join(parameters(f.source_text)) if f.language == "python" else ""
            self.symbols[f.id] = [*decl, takes]
        stored = self._load(cache_dir) if memory is None else memory
        self.links: dict[str, list[Links]] = stored.get("links", {})
        self.graph: dict[str, list[str]] = stored.get("graph", {})
        # `graph` reversed: kept up to date in `memory`, built on demand for a disk entry
        self.users: dict[str, set[str]] = stored.get("users", {})
        self.pruned: int = stored.get("pruned", 0)  # size of `graph` after the last pruning
        old_hashes = stored.get("hashes", {})
        changed = {i for i, h in self.hashes.items() if old_hashes.get(i) != h}
        self.changed = self.differences(stored["symbols"], stored["files"]) if stored else set()
        redeclared = {k[3:] for k in self.changed if k.startswith("?F ")}
        changed |= {f.id for f in functions if f.file_path in redeclared}
        dirty = self.dependants(self.changed | changed | (old_hashes.keys() - self.hashes.keys()))
        self.stale = (changed | {n[1:] for n in dirty if n[0] == "L"}) & self.hashes.keys()
        for node in dirty:
            for child in self.graph.pop(node, ()):
                if parents := self.users.get(child):
                    parents.discard(node)
        # a stale function keeps its flow links: they stand while no value moves differently
        self.flow_links = {i: links[2] for i, links in self.links.items() if links[2]}
        for i in [*self.links]:
            if i in self.stale or i not in self.hashes:
                del self.links[i]
        self.resave = bool(self.stale) or old_hashes.keys() != self.hashes.keys()
        self.flows: dict[str, str] = stored.get("flows", {})  # id -> digest of its flow facts
        # names the facts file written with these digests: any other one is not believed
        self.flow_stamp: str = stored.get("flow_stamp", "")
        self.flow_lines: dict[str, bytes] = {}
        # the JS/TS program value flow last read, and what it said of each function
        self.js_stamp: str = stored.get("js_stamp", "")
        self.js: dict[str, str] = stored.get("js", {})

    def _load(self, cache_dir: Path | None) -> dict[str, Any]:
        """The entry on disk for these files' root; empty when missing or corrupt."""
        assert cache_dir is not None
        root = os.path.commonpath(list(self.files)) if self.files else ""
        key = _sha(f"{rules_hash()}\0{root}")
        self.path = cache_dir / key[:2] / key
        try:
            stored: dict[str, Any] = json.loads(self.path.read_bytes())
            os.utime(self.path)
        except (OSError, ValueError):
            return {}  # resolve everything
        keys: list[str] = stored.get("keys", [])
        key_of = {str(n): k for n, k in enumerate(keys)}.__getitem__
        stored["graph"] = {
            key_of(n): list(map(key_of, ks.split())) for n, ks in stored.get("graph", {}).items()
        }
        return stored

    def dependants(self, dirty: set[str]) -> set[str]:
        """`dirty` and every node of the stored graph that reaches one of them."""
        if not dirty or not self.graph:
            return dirty
        if not self.users:
            self._reverse()
        users = self.users
        todo = list(dirty)
        while todo:
            new = [n for n in users.get(todo.pop(), ()) if n not in dirty]
            dirty.update(new)
            todo += new
        return dirty

    def _reverse(self) -> None:
        """Fill `users` from `graph`."""
        users = self.users
        for node, children in self.graph.items():
            for child in children:
                if (parents := users.get(child)) is None:
                    parents = users[child] = set()
                parents.add(node)

    def differences(self, symbols: dict[str, list[Any]], files: dict[str, str]) -> set[str]:
        """The keys whose lookups may now answer differently than when the entry was stored."""
        changed: set[str] = set()
        for i in symbols.keys() | self.symbols.keys():
            old, new = symbols.get(i), self.symbols.get(i)
            if old != new:
                for decl in (old, new):
                    if decl:
                        name, _, cls, bases, _, takes = decl
                        names_taken = takes.split(",")
                        changed.update(
                            "?S " + ",".join(names_taken[:n])
                            for n in range(2, len(names_taken) + 1)
                        )
                        names = (name, cls, *bases)
                        changed.update(f"?N {n.rpartition('.')[2]}" for n in names if n)
        for path in files.keys() | self.files.keys():
            was, now = files.get(path), self.files.get(path)
            if was == now:
                continue
            changed.add(f"?F {path}")
            if was is None or now is None:  # a module appeared or vanished
                changed.update(f"?M {s}" for s in path.replace("\\", "/").split("/"))
                changed.add(f"?M {Path(path).stem}")
            decls: list[list[dict[str, Any]]] = [
                json.loads(d) if d else [{}, {}, {}, {}] for d in (was, now)
            ]
            # imports, bare classes, variables, value references
            for before, after in zip(*decls, strict=True):
                for name in before.keys() | after.keys():
                    if before.get(name) != after.get(name):
                        changed.add(f"?N {name}")
                        changed.add(f"?N {name.rpartition('.')[2]}")
                        for value in (before.get(name), after.get(name)):
                            if isinstance(value, list):
                                changed.update(f"?N {v}" for v in value)
        return changed

    def get(self, f: ParsedFunction, phase: int) -> Links | None:
        """The stored links of `f` for this pass, None when it must be resolved again."""
        if f.id in self.stale:
            return None
        links = self.links.get(f.id)
        return [] if links is None else links[phase]

    def refresh_js(self, stamp: str, digests: dict[str, str]) -> None:
        """The JS/TS program changed: the functions value flow now answers differently for are
        resolved again, the others keep their links."""
        for i, digest in digests.items():
            if self.js.get(i, "") != digest and i not in self.stale:
                self.stale.add(i)
                self.links.pop(i, None)
        self.js_stamp, self.js, self.resave = stamp, digests, True

    def put(self, f: ParsedFunction, phase: int, links: Links) -> None:
        if links:
            self.links.setdefault(f.id, [[], [], []])[phase] = links
        elif f.id in self.links:
            self.links[f.id][phase] = []

    def flow_facts(
        self,
        functions: Sequence[ParsedFunction],
        wanted: Sequence[int],
        extract: Callable[[int], list[Any]],
        inert: Callable[[str, list[Any]], bool],
    ) -> tuple[Callable[[str], list[Any]], set[str], dict[str, Any] | None] | None:
        """None when no value moves differently, so the stored solution stands. Else the
        value-flow facts of any function of `wanted` (extracted again where stale), the ids
        whose facts changed or went away, and the stored solver state. The facts live in their
        own file, read only when something has to be solved; `save_flow` writes it back."""
        index = {functions[i].id: i for i in wanted}
        fresh: dict[str, bytes] = {}
        digests: dict[str, str] = {}  # "-" first: inert facts

        def add(fid: str) -> bytes:
            facts = extract(index[fid])
            text = json.dumps(facts, separators=(",", ":"))
            digests[fid] = ("-" if inert(fid, facts) else "+") + _sha(text)[:16]
            fresh[fid] = text.encode()
            return fresh[fid]

        for fid in index:
            if fid in self.stale or fid not in self.flows:
                add(fid)
        moved = {fid for fid, d in digests.items() if d != self.flows.get(fid)}
        gone = self.flows.keys() - index.keys()
        changed = any(fid in self.flows or digests[fid][0] != "-" for fid in moved) or any(
            self.flows[fid][0] != "-" for fid in gone
        )
        if digests or gone:
            self.resave = True
        if not changed:
            self.flows = {fid: digests.get(fid) or self.flows[fid] for fid in index}
            return None
        state, lines = self._stored_flow()
        for fid in index:
            if fid not in fresh and fid not in lines:
                add(fid)
        self.flow_lines = {fid: fresh.get(fid) or lines[fid] for fid in index}
        self.flows = {fid: digests.get(fid) or self.flows[fid] for fid in index}

        def load(fid: str) -> list[Any]:
            out: list[Any] = json.loads(self.flow_lines[fid])
            return out

        return load, moved | gone, state

    def _stored_flow(self) -> tuple[dict[str, Any] | None, dict[str, bytes]]:
        """The solver state and the facts the last run left; nothing when they are missing,
        corrupt or not of the same run: everything is then extracted and solved."""
        if self.memory is not None:
            return self.memory.get("flow_state"), self.memory.get("flow_lines", {})
        try:
            head, *rows = self.facts_path.read_bytes().split(b"\n")
            stored = json.loads(head)
            if stored["stamp"] != self.flow_stamp:
                return None, {}
            lines = {}
            for row in rows:
                key, _, text = row.partition(b"\t")
                lines[key.decode()] = text
            return stored["state"], lines
        except (OSError, ValueError, KeyError):
            return None, {}

    def save_flow(self, state: dict[str, Any]) -> None:
        """The facts and the solver state the next run starts from."""
        if self.memory is not None:
            self.memory.update(flow_state=state, flow_lines=self.flow_lines)
            return
        self.flow_stamp = os.urandom(8).hex()
        head = json.dumps({"stamp": self.flow_stamp, "state": state}, separators=(",", ":"))
        rows = (fid.encode() + b"\t" + text for fid, text in self.flow_lines.items())
        self._write(self.facts_path, b"\n".join((head.encode(), *rows)))

    def save(self, reads: dict[str, set[str]]) -> None:
        """Store what was resolved again, with the dependency graph the resolver recorded."""
        if not self.resave:
            if self.memory is not None:
                self._keep()
            return
        kept = bool(self.graph)  # part of it is from the last run
        users = self.users if self.users else None
        for node, children in reads.items():
            if node in self.graph:
                children = children.union(self.graph[node])
            self.graph[node] = list(children)
            if users is not None:
                for child in children:
                    if (parents := users.get(child)) is None:
                        parents = users[child] = set()
                    parents.add(node)
        # unreachable nodes cost only space: a long-lived process sweeps them when they pile up
        if kept and (
            self.memory is None or len(self.graph) > self.pruned * 1.2
        ):  # drop what no function's links hang from any more: deleted and renamed ones
            todo = [n for i in self.hashes if (n := f"L{i}") in self.graph]
            live = set(todo)
            while todo:
                new = [n for n in self.graph.get(todo.pop(), ()) if n not in live]
                live.update(new)
                todo += new
            self.graph = {n: ks for n, ks in self.graph.items() if n in live}
            self.pruned = len(self.graph)
            self.users = {}
        if self.memory is not None:
            self.pruned = self.pruned or len(self.graph)
            if not self.users:
                self._reverse()  # once, on the first build: not during a save
            self._keep()
            return
        table = _Numbers()
        number = table.__getitem__
        graph = {number(n): " ".join(map(number, ks)) for n, ks in self.graph.items()}
        blob = {
            "hashes": self.hashes,
            "symbols": self.symbols,
            "files": self.files,
            "links": self.links,
            "graph": graph,
            "keys": list(table),
            "flows": self.flows,
            "flow_stamp": self.flow_stamp,
            "js_stamp": self.js_stamp,
            "js": self.js,
        }
        self._write(self.path, json.dumps(blob, separators=(",", ":")).encode())

    @property
    def facts_path(self) -> Path:
        return self.path.with_name(f"{self.path.name}.flow")

    def _write(self, path: Path, data: bytes) -> None:
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_bytes(data)
            os.replace(tmp, path)
        except OSError as exc:
            logger.warning("cache write failed: %s", exc)
            tmp.unlink(missing_ok=True)

    def _keep(self) -> None:
        """Hand the entry back to the caller's `memory`."""
        assert self.memory is not None
        self.memory.update(
            hashes=self.hashes,
            symbols=self.symbols,
            files=self.files,
            links=self.links,
            graph=self.graph,
            users=self.users,
            pruned=self.pruned,
            flows=self.flows,
            js_stamp=self.js_stamp,
            js=self.js,
        )


class _Numbers(dict[str, str]):
    """Each dependency key -> its position in the stored key table, as text ready to join."""

    def __missing__(self, key: str) -> str:
        out = self[key] = str(len(self))
        return out


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()
