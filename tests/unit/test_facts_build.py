# Building a store: edge equivalence, memory bound, and no effect on the default analysis path.
from __future__ import annotations

import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest

import axiom.facts.build
from axiom.facts.build import EDGE_KINDS, build_store, graph_edges
from axiom.services.ast_service import ASTParser
from axiom.services.embed_service import Embedder
from axiom.services.gnn_service import DATA_FLOWS_TO, GraphEdge, IntentGraph, get_gnn
from axiom.workers.analysis_worker import AnalysisWorker
from tests.conftest import insert_project
from tests.unit.test_bench_equivalence import _sources
from tests.unit.test_worker import write


def _multiset(edges: list[GraphEdge]) -> Counter[tuple[str, str, str, str, float]]:
    return Counter(
        (e.source, e.target, e.type, e.confidence, e.weight) for e in edges if e.type in EDGE_KINDS
    )


def test_golden_edges_round_trip() -> None:
    parser = ASTParser()
    fns = [f for path, src in _sources().items() for f in parser.parse_file(path, src)]
    graph = get_gnn().build_graph(fns)
    graph.edges.append(GraphEdge(fns[0].id, fns[1].id, DATA_FLOWS_TO))
    graph.edges.append(GraphEdge(fns[0].id, fns[1].id, DATA_FLOWS_TO))
    store = build_store(fns, graph)
    assert _multiset(graph_edges(store)) == _multiset(graph.edges)
    assert len(store.by_kind("defines")) == len(graph.nodes) and store.skipped == 0


def test_dangling_edges_are_counted() -> None:
    graph = IntentGraph()
    graph.edges = [GraphEdge("a", "b", "CALLS"), GraphEdge("a", "b", "TOUCHES_SAME_FILE")]
    store = build_store([], graph)
    assert (store.skipped, len(store)) == (1, 0)


_MEMORY = """
import tracemalloc
from axiom.facts.build import build_store
from axiom.services.gnn_service import get_gnn
from tests.unit import test_insights_perf as perf
perf.N, perf.E = 30_000, 200_000  # about django
fns = perf.synth()
graph = get_gnn().build_graph(fns)
tracemalloc.start()
store = build_store(fns, graph)
print(tracemalloc.get_traced_memory()[1], len(store.by_kind("defines")), len(store))
"""


def test_large_graph_stays_small() -> None:
    root = Path(__file__).parents[2]
    out = subprocess.run(
        [sys.executable, "-c", _MEMORY], cwd=root, capture_output=True, text=True, check=True
    ).stdout.split()
    peak, defines, total = map(int, out[-3:])
    assert defines == 30_000 and total > 200_000
    assert peak < 150 * 1024 * 1024, f"{peak / 2**20:.0f} MB"


async def test_default_analysis_does_not_build_facts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_: object) -> None:
        raise AssertionError("step 1 has no consumer of the store")

    monkeypatch.setattr(axiom.facts.build, "build_store", boom)
    worker = AnalysisWorker()
    worker.embedder = Embedder(worker.embedder.settings)
    worker.embedder.provider = "local"
    await insert_project("facts")
    graph, _ = await worker.analyze_paths(
        "facts", [write(tmp_path / "a.py", "def one():\n    return 1\n")]
    )
    assert len(graph.nodes) == 1
