# Providers turn parser, resolver and taint outputs into facts.
from __future__ import annotations

from collections.abc import Iterator, Sequence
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


class _Builtin:
    """Shared identity of the built-in providers."""

    name = ""
    tier = "bare"

    def version(self) -> str:
        """Hash of the rule modules."""
        return rules_hash()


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
        """One `defines` per function, plus its imports and decorators."""
        version = self.version()
        # imports repeat for every function of a file: one attrs tuple per bound name
        names: dict[str, tuple[tuple[str, Attr], ...]] = {}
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
                attrs = names.get(local) or names.setdefault(local, (("name", local),))
                yield Fact("imports", fn.id, target, self.name, version, file=file, attrs=attrs)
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
            attrs = weights.get(e.weight) or weights.setdefault(e.weight, (("weight", e.weight),))
            yield Fact(
                EDGE_KINDS[e.type], e.source, e.target, self.name, version,
                confidence=e.confidence, file=file, attrs=attrs,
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


BUILTIN: tuple[Provider, ...] = (SyntaxProvider(), ResolverProvider(), TaintProvider())
