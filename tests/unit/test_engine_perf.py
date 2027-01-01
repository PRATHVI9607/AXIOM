"""Generous-limit performance tests (limits are 2-3x measured, not tight)."""

import random
import time

import pytest

from axiom.services.ast_service import ParsedFunction, function_id
from axiom.services.gnn_service import get_gnn
from axiom.services.predict_service import FailurePredictor


def synth(n: int = 10_000, calls: int = 30_000) -> list[ParsedFunction]:
    rnd = random.Random(7)
    fns = []
    for i in range(n):
        f = f"pkg{i % 50}/m{i % 400}.py"
        src = (
            "def f():\n    x = 1\n    if x:\n        return g(x)\n    return os.system(cmd)"
            if i % 97 == 0
            else "def f():\n    return 1"
        )
        fns.append(
            ParsedFunction(
                id=function_id(f, f"fn{i}", 0), file_path=f, language="python", function_name=f"fn{i}",
                start_line=1, end_line=8, source_text=src, qualified_name=f"fn{i}",
            )  # fmt: skip
        )
    for _ in range(calls):
        a, b = rnd.randrange(n), rnd.randrange(n)
        fns[a].call_refs.append([f"fn{b}", ""])
        fns[a].imports[f"fn{b}"] = f"pkg{b % 50}.m{b % 400}.fn{b}"  # resolve like real code
    for f in fns:
        f.calls = [c for c, _ in f.call_refs]
    return fns


@pytest.mark.timed
def test_build_graph_and_blast_radius_10k():
    fns = synth()
    t0 = time.process_time()
    g = get_gnn().build_graph(fns)
    build = time.process_time() - t0
    assert len(g.nodes) == 10_000 and len(g.edges) > 25_000
    assert build < 4.0, build  # ~0.5 s locally; slack for CI + coverage
    hubs = max(g.nodes, key=lambda n: len(g.callers(n)))
    p = FailurePredictor()
    t0 = time.process_time()
    res = p.predict_blast_radius(g, hubs)
    cold = time.process_time() - t0
    assert res and cold < 1.0, cold
    t0 = time.process_time()
    p.predict_blast_radius(g, hubs)
    assert time.process_time() - t0 < 0.2  # cached
    print(f"build={build * 1000:.0f}ms blast_cold={cold * 1000:.1f}ms")
