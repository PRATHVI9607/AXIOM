# Build a FactStore from parsed functions and their graph, and rebuild the edges from it.
from __future__ import annotations

from collections.abc import Sequence

from axiom.facts.providers import BUILTIN, EDGE_KINDS, Provider
from axiom.facts.store import FactStore
from axiom.services.ast_service import ParsedFunction
from axiom.services.gnn_service import GraphEdge, IntentGraph


def build_store(
    functions: Sequence[ParsedFunction],
    graph: IntentGraph,
    providers: Sequence[Provider] = BUILTIN,
) -> FactStore:
    """Every provider's facts about `graph`; `skipped` counts edges that point outside it."""
    store = FactStore()
    for provider in providers:
        store.add(provider.facts(functions, graph))
    store.skipped = sum(
        e.type in EDGE_KINDS and (e.source not in graph.nodes or e.target not in graph.nodes)
        for e in graph.edges
    )
    return store


def graph_edges(store: FactStore) -> list[GraphEdge]:
    """The CALLS, REF and DATA_FLOWS_TO edges the facts describe."""
    return [
        GraphEdge(f.subject, f.object, edge_type, weight, f.confidence)
        for edge_type, kind in EDGE_KINDS.items()
        for f in store.by_kind(kind)
        # a sink's own `flows` fact carries a verdict, not a weight: it is not an edge
        if (weight := f.attr("weight")) is not None
    ]
