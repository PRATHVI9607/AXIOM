"""Golden tests for blast radius: direction, reachability, honest paths."""

import pytest

from axiom.services.gnn_service import GraphEdge, GraphNode, IntentGraph
from axiom.services.predict_service import FailurePredictor


def make(edge_list, risk=None):
    g = IntentGraph()
    names = {x for e in edge_list for x in e[:2]} | set(risk or {})
    for n in names:
        g.nodes[n] = GraphNode(
            n, n.upper(), "python", f"{n}.py", risk_score=(risk or {}).get(n, 0.0)
        )
    for e in edge_list:
        g.edges.append(GraphEdge(e[0], e[1], "CALLS", e[2] if len(e) > 2 else 1.0))
    return g


def run(g, t, **kw):
    return FailurePredictor().predict_blast_radius(g, t, **kw)


def test_impact_flows_to_callers_only():
    g = make([("a", "b"), ("b", "c"), ("c", "d")])  # a calls b calls c calls d
    res = {r["function_id"]: r for r in run(g, "c")}
    assert set(res) == {"a", "b"}  # callers; callee d is not affected
    assert res["b"]["hops"] == 1 and res["a"]["hops"] == 2
    assert res["a"]["failure_path"] == ["C", "B", "A"] and res["a"]["path_ids"] == ["c", "b", "a"]
    assert res["b"]["impact"] > res["a"]["impact"]


def test_unrelated_high_risk_node_never_appears():
    g = make([("a", "b"), ("x", "y")], risk={"x": 1.0, "y": 1.0})
    assert {r["function_id"] for r in run(g, "b")} == {"a"}


def test_no_callers_gives_empty_and_unknown_raises():
    g = make([("a", "b")])
    assert run(g, "a") == []
    with pytest.raises(KeyError):
        run(g, "nope")


def test_cycles_terminate_and_exclude_target():
    g = make([("a", "b"), ("b", "c"), ("c", "a")])
    res = run(g, "a")
    assert {r["function_id"] for r in res} == {"b", "c"}
    for r in res:
        assert r["path_ids"][0] == "a" and len(set(r["path_ids"])) == len(r["path_ids"])


def test_path_edges_are_real_and_shortest():
    g = make([("a", "b"), ("b", "t"), ("a", "t"), ("e", "a")])
    res = {r["function_id"]: r for r in run(g, "t")}
    assert res["a"]["path_ids"] == ["t", "a"]  # direct beats a->b->t
    real = {(e.source, e.target) for e in g.edges}
    for r in res.values():
        p = r["path_ids"]
        assert all((p[i + 1], p[i]) in real for i in range(len(p) - 1))


def test_risk_scales_with_node_risk_and_bounds():
    g = make([("a", "t"), ("b", "t")], risk={"a": 1.0, "b": 0.0})
    r = {x["function_id"]: x for x in run(g, "t")}
    assert r["a"]["risk_score"] > r["b"]["risk_score"] > 0
    assert all(0 <= x["risk_score"] <= 1 for x in r.values())
    assert [x["risk_score"] for x in run(g, "t")] == sorted(
        (x["risk_score"] for x in r.values()), reverse=True
    )


def test_top_k_min_impact_and_reason():
    g = make([(f"n{i}", f"n{i + 1}") for i in range(10)], risk={"n0": 0.9})
    t = "n10"
    assert len(run(g, t)) == 10 and len(run(g, t, top_k=3)) == 3
    assert len(run(g, t, min_impact=0.5)) == 4  # 0.85, .72, .61, .52 survive
    g.nodes["n0"].features["signals"] = ["eval_call"]
    n0 = next(r for r in run(g, t) if r["function_id"] == "n0")
    assert "eval_call" in n0["failure_reason"] and "10 calls" in n0["failure_reason"]


def test_edge_weight_reduces_impact_and_cache_invalidates():
    g = make([("a", "t", 0.5), ("b", "t", 1.0)])
    p = FailurePredictor()
    r = {x["function_id"]: x for x in p.predict_blast_radius(g, "t")}
    assert r["a"]["impact"] < r["b"]["impact"]
    g.edges.append(GraphEdge("c", "t", "CALLS", 1.0))
    g.nodes["c"] = GraphNode("c", "C", "python", "c.py")
    assert "c" in {x["function_id"] for x in p.predict_blast_radius(g, "t")}


def test_concurrent_queries_never_raise():
    from concurrent.futures import ThreadPoolExecutor

    g = make([(f"n{i}", f"n{i + 1}") for i in range(60)])
    p = FailurePredictor()

    def q(i):
        return len(p.predict_blast_radius(g, f"n{i % 60 + 1}"))

    with ThreadPoolExecutor(8) as ex:
        assert all(r > 0 for r in ex.map(q, range(400)))  # >32 targets forces evictions
