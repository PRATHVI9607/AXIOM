# Built-in providers: facts mirror the parsed functions and the intent graph.
from __future__ import annotations

from axiom.facts.providers import BUILTIN, ResolverProvider, SyntaxProvider, TaintProvider
from axiom.services.ast_service import ASTParser, ParsedFunction
from axiom.services.gnn_service import (
    CALLS,
    DATA_FLOWS_TO,
    GraphEdge,
    IntentGraph,
    get_gnn,
)
from axiom.services.scan_cache import rules_hash

SRC = (
    "import os\n\n\n"
    "def f(cmd):\n    os.system(cmd)\n    return g(cmd)\n\n\n"
    "@route('/x')\ndef g(x):\n    return x\n\n\n"
    "def f(a):\n    return a\n"
)


def _built() -> tuple[list[ParsedFunction], IntentGraph]:
    fns = ASTParser().parse_file("m.py", SRC)
    return fns, get_gnn().build_graph(fns)


def test_syntax_defines_every_function() -> None:
    fns, graph = _built()
    facts = list(SyntaxProvider().facts(fns, graph))
    defines = [f for f in facts if f.kind == "defines"]
    assert len(defines) == len(fns) == 3
    assert len({f.object for f in defines}) == 3  # two `def f` stay apart
    assert {(f.subject, f.file) for f in defines} == {("m.py", "m.py")}
    assert defines[0].attr("start_line") == 4 and defines[0].attr("language") == "python"
    assert any(f.kind == "imports" and f.object == "os" and f.attr("name") == "os" for f in facts)
    assert [(f.subject, f.object) for f in facts if f.kind == "decorates"] == [
        ("@route('/x')", fns[1].id)
    ]
    assert {f.provider_version for f in facts} == {rules_hash()}
    assert {f.tier for f in facts} == {"bare"}


def test_resolver_mirrors_call_edges() -> None:
    fns, graph = _built()
    facts = list(ResolverProvider().facts(fns, graph))
    want = {(e.source, e.target, e.confidence) for e in graph.edges if e.type == CALLS}
    assert want
    assert {(f.subject, f.object, f.confidence) for f in facts if f.kind == "calls"} == want


def test_taint_mirrors_signals() -> None:
    fns, graph = _built()
    facts = list(TaintProvider().facts(fns, graph))
    want = {(i, s) for i, n in graph.nodes.items() for s in n.features["signals"]}
    assert want
    assert {(f.subject, f.object) for f in facts if f.kind == "spec"} == want
    assert {(f.subject, f.object, f.attr("source")) for f in facts if f.kind == "flows"} == {
        (i, k, v) for i, n in graph.nodes.items() for k, v in n.features.get("taint", {}).items()
    }


def test_dangling_edge_is_skipped_not_raised() -> None:
    fns, graph = _built()
    graph.edges += [
        GraphEdge(fns[0].id, "gone", CALLS),
        GraphEdge("gone", fns[0].id, DATA_FLOWS_TO),
    ]
    for p in BUILTIN:
        assert all("gone" not in (f.subject, f.object) for f in p.facts(fns, graph))


def test_repeated_flow_edges_stay_distinct() -> None:
    fns, graph = _built()
    edge = GraphEdge(fns[0].id, fns[1].id, DATA_FLOWS_TO)
    graph.edges += [edge, edge]
    flows = [f for f in TaintProvider().facts(fns, graph) if f.object == fns[1].id]
    assert len(set(flows)) == 2
