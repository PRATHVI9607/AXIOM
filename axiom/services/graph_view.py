"""Bounded views of the intent graph: function list, per-file findings and neighbourhoods."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from axiom.services.gnn_service import GraphNode, IntentGraph, Use, prod_nodes

NEIGHBOURS_PER_SEED = 4


def signals_of(node: GraphNode) -> list[str]:
    """Matched risk-signal names of a node."""
    return [str(x) for x in (node.features or {}).get("signals", [])]


def risk_order(node: GraphNode) -> tuple[float, int, str]:
    """Sort key: riskiest first, then longest, then id."""
    return (-node.risk_score, node.start_line - node.end_line, node.id)


def matching(
    graph: IntentGraph,
    *,
    q: str = "",
    min_risk: float = 0.0,
    risk_max: float = 1.0,
    include_tests: bool = False,
) -> list[GraphNode]:
    """Functions passing the filters, unsorted."""
    needle = q.lower()
    return [
        n
        for n in prod_nodes(graph, include_tests)
        if min_risk <= n.risk_score <= risk_max
        and (not needle or needle in n.label.lower() or needle in n.file_path.lower())
    ]


def file_findings(graph: IntentGraph, include_tests: bool = False) -> list[dict[str, Any]]:
    """One row per file: worst risk, function count, all signals and the riskiest function."""
    by_file: dict[str, list[GraphNode]] = defaultdict(list)
    for n in prod_nodes(graph, include_tests):
        by_file[n.file_path].append(n)
    rows: list[dict[str, Any]] = []
    for path, nodes in by_file.items():
        top = min(nodes, key=risk_order)
        rows.append(
            {
                "file_path": path,
                "risk_score": top.risk_score,
                "functions": len(nodes),
                "signals": sorted({s for n in nodes for s in signals_of(n)}),
                "top_id": top.id,
                "top_name": top.label,
                "top_signals": signals_of(top),
            }
        )
    rows.sort(key=lambda r: (-r["risk_score"], r["file_path"]))
    return rows


def neighbourhood(
    graph: IntentGraph,
    seeds: list[GraphNode],
    *,
    focus: list[str],
    include: list[str],
    wanted: set[str],
    limit: int,
) -> list[GraphNode]:
    """At most `limit` nodes: `focus` and all their neighbours, `include`, then the seeds with a
    few neighbours each. Unknown ids (from before a re-analysis) are ignored.
    """
    adjacent: dict[str, set[str]] = defaultdict(set)
    for e in graph.edges_for(Use.VIEW):
        if e.type.upper() in wanted and e.source != e.target:
            adjacent[e.source].add(e.target)
            adjacent[e.target].add(e.source)
    picked: dict[str, GraphNode] = {}

    def add(ids: list[str]) -> None:
        for i in ids:
            if len(picked) >= limit:
                return
            node = graph.nodes.get(i)
            if node is not None:
                picked.setdefault(i, node)

    def ranked(node_id: str) -> list[str]:
        near = [graph.nodes[i] for i in adjacent.get(node_id, ()) if i in graph.nodes]
        return [n.id for n in sorted(near, key=risk_order)]

    add(focus)
    for f in focus:
        add(ranked(f))
    add(include)
    for seed in seeds:
        add([seed.id, *ranked(seed.id)[:NEIGHBOURS_PER_SEED]])
    return list(picked.values())
