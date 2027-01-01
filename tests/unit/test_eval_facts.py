# The store-vs-graph check must notice a lost, extra or duplicated fact.
from __future__ import annotations

from axiom.facts.build import build_store
from axiom.services.ast_service import ASTParser
from axiom.services.gnn_service import get_gnn
from scripts import eval_facts as ev

SRC = "import os\n\n\ndef f(cmd):\n    os.system(cmd)\n    return g(cmd)\n\n\ndef g(x):\n    return x\n"


def test_mismatches_are_counted_as_multisets() -> None:
    fns = ASTParser().parse_file("m.py", SRC)
    graph = get_gnn().build_graph(fns)
    store = build_store(fns, graph)
    assert ev.mismatches(fns, graph, store) == []
    node = graph.nodes[fns[0].id]
    assert node.features["signals"] and node.features["taint"]
    node.features["signals"] = node.features["signals"] * 2  # a set comparison would miss this
    assert ev.mismatches(fns, graph, store) == ["signals"]
    node.features["signals"] = []
    node.features["taint"] = {}
    graph.edges = []
    assert ev.mismatches(fns, graph, store) == ["edges", "signals", "taint"]
