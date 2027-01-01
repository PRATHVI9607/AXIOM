# Built-in providers: facts mirror the parsed functions and the intent graph.
from __future__ import annotations

import importlib
from pathlib import Path

import pytest

from axiom.facts import providers
from axiom.facts.providers import BUILTIN, ResolverProvider, SyntaxProvider, TaintProvider
from axiom.services.ast_service import ASTParser, ParsedFunction
from axiom.services.gnn_service import (
    CALLS,
    DATA_FLOWS_TO,
    GraphEdge,
    IntentGraph,
    get_gnn,
)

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
    # one per file and bound name, however many functions share it (spec §1)
    assert [(f.subject, f.object, f.attr("name")) for f in facts if f.kind == "imports"] == [
        ("m.py", "os", "os")
    ]
    assert [(f.subject, f.object) for f in facts if f.kind == "decorates"] == [
        ("@route('/x')", fns[1].id)
    ]
    assert {f.provider_version for f in facts} == {SyntaxProvider().version()}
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


def test_version_changes_with_the_provider_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "facts_plugin.py"
    source.write_text(
        "from axiom.facts.providers import SyntaxProvider\nclass Plugin(SyntaxProvider): pass\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    plugin = importlib.import_module("facts_plugin").Plugin()
    before = plugin.version()
    assert before != SyntaxProvider().version()
    source.write_text(source.read_text() + "# now states something else\n")
    providers._source_hash.cache_clear()  # a new process starts with an empty cache
    assert plugin.version() != before


def test_version_covers_the_facts_package_and_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    assert {p.name for p in providers._package_sources()} >= {"model.py", "providers.py"}
    before = SyntaxProvider().version()
    monkeypatch.setattr(providers, "rules_hash", lambda: "other rules")
    providers._source_hash.cache_clear()
    assert SyntaxProvider().version() != before
    providers._source_hash.cache_clear()
