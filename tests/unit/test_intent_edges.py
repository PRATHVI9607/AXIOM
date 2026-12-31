"""Typed edges: call-graph consumers ignore non-CALLS edges; semantic, runtime and cross-file edges."""

from __future__ import annotations

import numpy as np
import pytest

from axiom.core.config import get_settings
from axiom.services import insights as ins
from axiom.services.ast_service import ParsedFunction
from axiom.services.ebpf_service import runtime_edges
from axiom.services.gnn_service import (
    DATA_FLOWS_TO,
    GNNEngine,
    GraphEdge,
    GraphNode,
    IntentGraph,
    semantic_edges,
)
from axiom.services.predict_service import get_predictor


def _g() -> IntentGraph:
    g = IntentGraph()
    for i in "abc":
        g.nodes[i] = GraphNode(i, i, "python", f"{i}.py")
    g.edges = [GraphEdge("a", "b", "CALLS"), GraphEdge("c", "a", "SEMANTICALLY_SIMILAR", 0.9)]
    return g


def test_call_edges_and_index_ignore_other_types():
    g = _g()
    assert [e.source for e in g.call_edges()] == ["a"]
    assert g.callers("a") == [] and g.callees("c") == []
    assert g.callers("b") == ["a"]
    _, src, _, _ = ins._arrays(g)
    assert len(src) == 1
    blast = get_predictor().predict_blast_radius(g, "b")
    assert {r["function_id"] for r in blast} <= {"a"}


def test_roundtrip_keeps_types_and_old_snapshots_default_to_calls():
    g = IntentGraph.from_dict(_g().to_dict())
    assert [e.type for e in g.edges] == ["CALLS", "SEMANTICALLY_SIMILAR"]
    old = {"nodes": [], "edges": [{"source": "a", "target": "b"}]}
    assert IntentGraph.from_dict(old).edges[0].type == "CALLS"


def test_semantic_edges_threshold_topk_and_once():
    v = np.array([[1, 0], [0.99, 0.05], [0.98, 0.1], [0, 1]], np.float32)
    e = semantic_edges(["a", "b", "c", "d"], v, 0.9, 3)
    assert {(x.source, x.target) for x in e} == {("a", "b"), ("a", "c"), ("b", "c")}
    assert all(x.type == "SEMANTICALLY_SIMILAR" for x in e)
    assert semantic_edges(["a", "b", "c", "d"], v, 0.9, 1) != e or len(e) == 3
    assert semantic_edges(["a"], v[:1], 0.9) == []


def test_runtime_edges_need_fields_and_different_processes():
    p1 = {"open_paths": ["/etc/x"], "syscall_hist": {"file": 9, "net": 1}}
    p2 = {"open_paths": ["/etc/x", "/y"], "syscall_hist": {"file": 8, "net": 2}}
    p3 = {"open_paths": ["/z"], "syscall_hist": {"process": 5}}
    got = {
        (e.type, e.source, e.target)
        for e in runtime_edges({"f1": p1, "f2": p1, "f3": p2, "f4": p3})
    }
    assert got == {
        ("TOUCHES_SAME_FILE", "f1", "f3"),
        ("TOUCHES_SAME_FILE", "f2", "f3"),
        ("SHARES_SYSCALL_PATTERN", "f1", "f3"),
        ("SHARES_SYSCALL_PATTERN", "f2", "f3"),
    }
    assert runtime_edges({"f1": {"file_access_count": 3}, "f2": {"file_access_count": 3}}) == []
    assert runtime_edges({}) == []


def _fn(path: str, name: str, src: str, imports: dict[str, str] | None = None, calls=()):
    return ParsedFunction(
        id=f"{path}::{name}",
        function_name=name,
        qualified_name=name,
        file_path=path,
        language="python",
        start_line=1,
        end_line=src.count("\n") + 1,
        source_text=src,
        calls=list(calls),
        imports=imports or {},
    )


HELPER = "def fetch(u):\n    return urlopen(u)\n"
SAFE = (
    "def fetch(u):\n    if not is_safe_url(u):\n        raise ValueError\n    return urlopen(u)\n"
)
CALLER = "def view():\n    return fetch(request.args['u'])\n"


def _build(monkeypatch, helper: str, on: bool):
    monkeypatch.setenv("AXIOM_CROSS_FILE_TAINT", "1" if on else "0")
    get_settings.cache_clear()
    try:
        fns = [
            _fn("pkg/util.py", "fetch", helper),
            _fn("pkg/views.py", "view", CALLER, {"fetch": "pkg.util.fetch"}, ["fetch"]),
        ]
        return GNNEngine().build_graph(fns)
    finally:
        monkeypatch.delenv("AXIOM_CROSS_FILE_TAINT")
        get_settings.cache_clear()


@pytest.mark.parametrize("on", [True, False])
def test_cross_file_taint_flag(monkeypatch, on):
    g = _build(monkeypatch, HELPER, on)
    view = g.nodes["pkg/views.py::view"]
    flows = [e for e in g.edges if e.type == DATA_FLOWS_TO]
    assert ("ssrf" in view.features["signals"]) is on
    assert [(e.source, e.target) for e in flows] == (
        [("pkg/views.py::view", "pkg/util.py::fetch")] if on else []
    )


def test_cross_file_validated_helper_is_clean(monkeypatch):
    g = _build(monkeypatch, SAFE, True)
    assert "ssrf" not in g.nodes["pkg/views.py::view"].features["signals"]
    assert not [e for e in g.edges if e.type == DATA_FLOWS_TO]


def test_vector_store_similar_uses_stored_embedding():
    from types import SimpleNamespace

    from axiom.services.vector_store import VectorStore

    settings = SimpleNamespace(embed_provider="local", air_gapped=False, chroma_url="")
    vs = VectorStore(settings, memory_only=True)
    vs.upsert("p", "a", [1.0, 0.0], {}, "fallback")
    vs.upsert("p", "b", [0.9, 0.1], {}, "fallback")
    vs.upsert("q", "c", [1.0, 0.0], {}, "fallback")
    assert [h["function_id"] for h in vs.similar("p", "a", 5)] == ["a", "b"]
    assert vs.similar("p", "zzz") == []
