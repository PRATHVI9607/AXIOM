# Providers turn parser, resolver and taint outputs into facts.
from __future__ import annotations

import hashlib
import inspect
from collections.abc import Iterator, Sequence
from functools import cache
from pathlib import Path
from typing import Protocol

from axiom.facts.model import Attr, Fact
from axiom.services.ast_service import ParsedFunction
from axiom.services.gnn_service import CALLS, DATA_FLOWS_TO, REF, GraphEdge, IntentGraph
from axiom.services.scan_cache import rules_hash

# edge types a provider turns into facts, and the fact kind of each
EDGE_KINDS = {CALLS: "calls", REF: "refs", DATA_FLOWS_TO: "flows"}


class Provider(Protocol):
    """A pure function from parsed functions and their graph to facts."""

    name: str
    tier: str

    def version(self) -> str:
        """Changes whenever the provider could say something different."""
        ...

    def facts(self, functions: Sequence[ParsedFunction], graph: IntentGraph) -> Iterator[Fact]:
        """The facts this provider states."""
        ...


def _package_sources() -> list[Path]:
    """The modules of this package: the code that extracts and shapes facts."""
    return sorted(Path(__file__).parent.glob("*.py"))


@cache
def _source_hash(module: str) -> str:
    """Hash of the scan rules, this package and `module` (a provider's source file)."""
    h = hashlib.sha256(rules_hash().encode())
    for path in [*_package_sources(), Path(module)]:
        h.update(path.read_bytes())
    return h.hexdigest()[:16]


class _Builtin:
    """Shared identity of the built-in providers."""

    name = ""
    tier = "bare"

    def version(self) -> str:
        """Hash of every source that decides what this provider states."""
        return _source_hash(inspect.getfile(type(self)))


def _edges(graph: IntentGraph, *types: str) -> Iterator[tuple[GraphEdge, str]]:
    """Edges of `types` with both ends in the graph, each with its source's file."""
    nodes = graph.nodes
    for e in graph.edges:
        if e.type in types and e.target in nodes and (source := nodes.get(e.source)):
            yield e, source.file_path


class SyntaxProvider(_Builtin):
    """`defines`, `imports` and `decorates` from the parsed functions."""

    name = "syntax"

    def facts(self, functions: Sequence[ParsedFunction], graph: IntentGraph) -> Iterator[Fact]:
        """One `defines` per function and its decorators; imports once per file."""
        version = self.version()
        # every function of a file carries the file's imports: state each binding once
        bound: set[tuple[str, str, str]] = set()
        for fn in functions:
            file = fn.file_path
            span: tuple[tuple[str, Attr], ...] = (
                ("start_line", fn.start_line),
                ("end_line", fn.end_line),
                ("class_name", fn.class_name),
                ("language", fn.language),
            )
            yield Fact("defines", file, fn.id, self.name, version, file=file, attrs=span)
            for local, target in fn.imports.items():
                if (file, local, target) in bound:
                    continue
                bound.add((file, local, target))
                attrs = (("name", local),)
                yield Fact("imports", file, target, self.name, version, file=file, attrs=attrs)
            for text in fn.decorators:
                yield Fact("decorates", text, fn.id, self.name, version, file=file)


class ResolverProvider(_Builtin):
    """`calls` and `refs` from the resolved edges."""

    name = "resolver"

    def facts(self, functions: Sequence[ParsedFunction], graph: IntentGraph) -> Iterator[Fact]:
        """One fact per CALLS or REF edge."""
        version = self.version()
        weights: dict[float, tuple[tuple[str, Attr], ...]] = {}
        for e, file in _edges(graph, CALLS, REF):
            if e.type == CALLS and (e.source, e.target) in graph.compiled:
                continue  # `TypeScriptProvider` states these
            attrs = weights.get(e.weight) or weights.setdefault(e.weight, (("weight", e.weight),))
            yield Fact(
                EDGE_KINDS[e.type], e.source, e.target, self.name, version,
                confidence=e.confidence, file=file, attrs=attrs,
            )  # fmt: skip


class TypeScriptProvider(_Builtin):
    """`calls` the TypeScript compiler resolved (boosted tier, JS/TS)."""

    name = "typescript"
    tier = "boosted"

    def facts(self, functions: Sequence[ParsedFunction], graph: IntentGraph) -> Iterator[Fact]:
        """One exact fact per call edge the compiler proved."""
        version = f"{self.version()}+{graph.compiler}"
        for e, file in _edges(graph, CALLS):
            if (e.source, e.target) in graph.compiled:
                yield Fact(
                    "calls", e.source, e.target, self.name, version, tier=self.tier,
                    confidence=e.confidence, file=file, attrs=(("weight", e.weight),),
                )  # fmt: skip


class TaintProvider(_Builtin):
    """`spec` per risk signal, `flows` per tainted sink and per cross-function flow."""

    name = "taint"

    def facts(self, functions: Sequence[ParsedFunction], graph: IntentGraph) -> Iterator[Fact]:
        """Signals and taint verdicts of each node, then the DATA_FLOWS_TO edges."""
        version = self.version()
        for node_id, node in graph.nodes.items():
            file = node.file_path
            for signal in node.features.get("signals", ()):
                yield Fact("spec", node_id, signal, self.name, version, file=file)
            for kind, source in node.features.get("taint", {}).items():
                attrs = (("source", source), ("kind", kind))
                yield Fact("flows", node_id, kind, self.name, version, file=file, attrs=attrs)
        seen: dict[tuple[str, str], int] = {}
        for e, file in _edges(graph, DATA_FLOWS_TO):
            # the graph may list one flow twice; "n" keeps the copies distinct
            n = seen.get((e.source, e.target), 0)
            seen[(e.source, e.target)] = n + 1
            attrs = (("weight", e.weight), ("n", n))
            yield Fact(
                "flows", e.source, e.target, self.name, version,
                confidence=e.confidence, file=file, attrs=attrs,
            )  # fmt: skip


BUILTIN: tuple[Provider, ...] = (
    SyntaxProvider(),
    ResolverProvider(),
    TypeScriptProvider(),
    TaintProvider(),
)
