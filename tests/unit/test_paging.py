"""paginate: search, sort direction defaults, offsets; neighbourhood stays bounded."""

from __future__ import annotations

from axiom.services.gnn_service import GraphEdge, GraphNode, IntentGraph
from axiom.services.graph_view import neighbourhood
from axiom.services.paging import ListQuery, paginate

ROWS = [{"name": "b", "n": 1}, {"name": "a", "n": 3}, {"name": "c", "n": 3}]
KEYS = {"name": lambda r: r["name"], "n": lambda r: r["n"]}


def _page(**query: object) -> tuple[list[str], int]:
    rows, total = paginate(ROWS, ListQuery(**query), text=lambda r: r["name"], keys=KEYS)
    return [r["name"] for r in rows], total


def test_defaults_return_everything_in_order() -> None:
    assert _page() == (["b", "a", "c"], 3)


def test_sort_direction_offset_and_search() -> None:
    assert _page(sort="n") == (["a", "c", "b"], 3)  # numbers descend; ties keep order
    assert _page(sort="name") == (["a", "b", "c"], 3)  # text ascends
    assert _page(sort="name", order="desc", limit=1, offset=1) == (["b"], 3)
    assert _page(q="A") == (["a"], 1)
    assert _page(limit=5, offset=9) == ([], 3)


def test_neighbourhood_is_capped_and_ignores_unknown_ids() -> None:
    graph = IntentGraph()
    for i in range(20):
        graph.nodes[f"f{i}"] = GraphNode(
            id=f"f{i}", label=f"f{i}", language="python", file_path="a.py",
            start_line=1, end_line=2, risk_score=i / 20,
        )  # fmt: skip
    graph.edges.extend(GraphEdge("f0", f"f{i}", "CALLS", 1.0) for i in range(1, 20))
    got = neighbourhood(graph, [], focus=["f0", "gone"], include=[], wanted={"CALLS"}, limit=5)
    assert [n.id for n in got] == ["f0", "f19", "f18", "f17", "f16"]  # riskiest neighbours first
    hub = [graph.nodes["f0"]]
    assert len(neighbourhood(graph, hub, focus=[], include=[], wanted={"CALLS"}, limit=50)) == 5
    assert len(neighbourhood(graph, [], focus=[], include=["f3"], wanted={"CALLS"}, limit=5)) == 1
