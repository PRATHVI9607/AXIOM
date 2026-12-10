# Generous CI-safe performance limits (3x the targets) for insights on a 10k-function graph.
from __future__ import annotations

import random
import time

from axiom.services import insights as ins
from axiom.services.ast_service import ParsedFunction, function_id
from axiom.services.gnn_service import get_gnn

N, E = 10_000, 30_000
KINDS = ("helper{h}(x, {c})", "[y for y in x if y > {c}]", "x.get('a{c}')", "len(x[{c}])",
         "{c}", "max(x, key=helper{h})", "str(x)", "x[{c}:]", "(x, {c})", "not x")  # fmt: skip
OPS = ("+", "-", "*", "and", "or", "if x else", "==", "<", "%", "//")


def synth() -> list[ParsedFunction]:
    rnd = random.Random(11)
    fns = []
    for i in range(N):
        f = f"pkg{i % 50}/m{i % 400}.py"
        # statement shapes vary (kind x operator) so token streams differ like real code
        body = "\n".join(
            f"    v{k} = {rnd.choice(KINDS).format(h=rnd.randrange(900), c=rnd.randrange(50))}"
            f" {rnd.choice(OPS)} {rnd.choice(KINDS).format(h=rnd.randrange(900), c=rnd.randrange(50))}"
            for k in range(9)
        )
        src = f"def fn{i}(x):\n{body}\n    if x:\n        return v0\n    return v7"
        fns.append(
            ParsedFunction(
                id=function_id(f, f"fn{i}", 0), file_path=f, language="python", function_name=f"fn{i}",
                start_line=1, end_line=12, source_text=src, qualified_name=f"fn{i}",
            )  # fmt: skip
        )
    for _ in range(E):
        a, b = rnd.randrange(N), rnd.randrange(N)
        fns[a].call_refs.append([f"fn{b}", ""])
        # Python bare calls resolve through an import (or the same file), like real code
        fns[a].imports[f"fn{b}"] = f"pkg{b % 50}.m{b % 400}.fn{b}"
    for f in fns:
        f.calls = [c for c, _ in f.call_refs]
    return fns


def timed(label: str, fn, limit: float):  # type: ignore[no-untyped-def]
    t0 = time.process_time()
    out = fn()
    dt = time.process_time() - t0
    print(f"insights {label}: {dt:.3f}s (CI limit {limit}s)")
    assert dt < limit, f"{label} took {dt:.2f}s"
    return out


def test_insights_perf_10k_functions_30k_edges():
    fns = synth()
    g = get_gnn().build_graph(fns)
    assert len(g.nodes) == N and len(g.edges) > 25_000
    timed("dead_code", lambda: ins.dead_code(g, fns), 3)
    timed("cycles(file)", lambda: ins.cycles(g, level="file"), 3)
    timed("cycles(function)", lambda: ins.cycles(g, level="function"), 3)
    top = timed("hotspots", lambda: ins.hotspots(g, top=20), 3)
    assert len(top) == 20
    timed("articulation_points", lambda: ins.articulation_points(g), 3)
    timed("modules", lambda: ins.modules(g), 3)
    timed("clones", lambda: ins.clones(fns), 8)  # ~6 s under coverage on a loaded machine
    # 11 s: the fixture now carries 30k imports (import-aware coupling), like real code
    s = timed("summary", lambda: ins.summary(g, fns), 11)
    print(f"insights summary result: {s['dead']} cycles={s['cycles']} clones={s['clones']}")
