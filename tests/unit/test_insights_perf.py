# Generous CI-safe performance limits (3x the targets) for insights on a 10k-function graph.
from __future__ import annotations

import os
import random
import subprocess
import sys
import time
from pathlib import Path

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


def family_cost() -> tuple[float, int]:
    """(time of clones on 6000 near clones / time on 6000 identical ones, bodies grouped).

    Identical bodies only cost the per-function work, so the ratio is the price of comparing them
    and does not depend on how fast or loaded the machine is.
    """
    shapes = [
        "x = a.f(b, 1)", "if a > 1: b = c", "for q in a: q()", "y = [i for i in a if i]",
        "z = {1: a, 2: -b}", "with a as w: w.x += 1", "v = not a or b and c", "del a.b[c]",
        "assert a is None, b % 2", "d = a[1:2] ** 3", "t = lambda u: u or ~u", "raise E(a) from b",
    ]  # fmt: skip
    rnd = random.Random(1)
    base = ["    " + rnd.choice(shapes) for _ in range(30)]
    near, same = [], []
    for i in range(6000):
        body = list(base)
        body[rnd.randrange(30)] = "    " + " ".join(rnd.choice("+-*/.,") for _ in range(9))
        for out, lines in ((near, body), (same, base)):
            src = f"def fn{i}(a, b, c):\n" + "\n".join(lines)
            out.append(ParsedFunction(str(i), f"m{i}.py", "python", f"fn{i}", 1, 31, src))
    t0 = time.process_time()
    ins.clones(same)
    t1 = time.process_time()
    groups = ins.clones(near)
    ratio = (time.process_time() - t1) / (t1 - t0)
    return ratio, sum(len(g["members"]) for g in groups)


def in_subprocess(code: str) -> str:
    """Run `code` in a plain interpreter (coverage tracing skews ratios); its stdout."""
    root = Path(__file__).parents[2]
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=root,
        env={**os.environ, "PYTHONPATH": str(root)},
        capture_output=True,
        text=True,
        check=True,
        timeout=600,
    ).stdout


def test_clones_perf_large_near_clone_family() -> None:
    # A plain subprocess: coverage tracing slows the two halves very differently.
    code = "from tests.unit.test_insights_perf import family_cost; print(*family_cost())"
    ratio, grouped = in_subprocess(code).split()
    print(f"insights clones(family): {float(ratio):.1f}x the identical-bodies cost (limit 4)")
    assert float(ratio) < 4  # ~2 now; ~7 when each pair was re-examined per LSH band
    assert int(grouped) > 5000  # no bucket cap: (nearly) every body finds a group


def star_cost() -> float:
    """CPU seconds of clones on 6000 loose variants of one body over the time on 6000 copies.

    Most variants are alike enough to be LSH candidates but not clones, the worst case for the
    exact comparison.
    """
    words = "if for while return and or not in is None True False def class with try pass break"
    ops = list("+-*/%&|^<>=~!.,:;?@") + [*words.split(), "yield", "lambda"]
    rnd = random.Random(1)
    template = [rnd.choice(ops) + " x " for _ in range(300)]
    loose, same = [], []
    for k in range(6000):
        toks = [t if rnd.random() > 0.03 else rnd.choice(ops) + " x " for t in template]
        for out, body in ((loose, toks), (same, template)):
            src = "def f():\n" + "".join(
                "    " + "".join(body[i : i + 10]) + "\n" for i in range(0, 300, 10)
            )
            out.append(ParsedFunction(str(k), f"m{k}.py", "python", f"f{k}", 1, 31, src))
    t0 = time.process_time()
    ins.clones(same)
    t1 = time.process_time()
    ins.clones(loose)
    return (time.process_time() - t1) / (t1 - t0)


def test_cycles_perf_40k_node_component() -> None:
    n = 40_000
    ring = [(i, (i + step) % n, 1.0) for step in (1, 2) for i in range(n)]
    chords = [((i * 7919) % n, (i * 104729 + 1) % n, 1.0) for i in range(n)]
    edges = list({e[:2]: e for e in ring + chords if e[0] != e[1]}.values())
    fas = ins._els_back_edges(n, edges)
    out, minimal = timed("prune_fas(40k)", lambda: ins._prune_fas(n, edges, fas), 10)
    assert not minimal and 0 < len(out) <= len(fas)


def test_clones_perf_loose_variants() -> None:
    code = "from tests.unit.test_insights_perf import star_cost; print(star_cost())"
    ratio = float(in_subprocess(code))
    print(f"insights clones(star): {ratio:.1f}x the identical-bodies cost (limit 6)")
    assert ratio < 6  # ~3 now; ~10 when every LSH candidate got the exact comparison
