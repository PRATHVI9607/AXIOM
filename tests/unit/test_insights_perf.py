# Generous CI-safe performance limits (3x the targets) for insights on a 10k-function graph.
from __future__ import annotations

import random
import sys
import threading
import time
from functools import partial

import numpy as np
import pytest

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


@pytest.mark.skipif(
    sys.gettrace() is not None, reason="would time the coverage tracer; run without --cov"
)
def test_insights_perf_10k_functions_30k_edges():
    fns = synth()
    g = get_gnn().build_graph(fns)
    assert len(g.nodes) == N and len(g.edges) > 25_000
    timed("dead_code", lambda: ins.dead_code(g, fns), 3)
    top = timed("hotspots", lambda: ins.hotspots(g, top=20), 3)
    assert len(top) == 20
    timed("articulation_points", lambda: ins.articulation_points(g), 3)
    timed("modules", lambda: ins.modules(g), 3)
    timed("clones", lambda: ins.clones(fns), 8)  # ~6 s under coverage on a loaded machine
    # 11 s: the fixture now carries 30k imports (import-aware coupling), like real code
    s = timed("summary", lambda: ins.summary(g, fns), 11)
    print(f"insights summary result: {s['dead']} cycles={s['cycles']} clones={s['clones']}")


def count_lines(fn) -> int:  # type: ignore[no-untyped-def]
    """Lines of insights.py executed by `fn()`: its work, whatever the machine or its load.

    Traced in a thread of its own so that a coverage tracer on this one stays in place.
    """
    lines = 0

    def local(frame, event, arg):  # type: ignore[no-untyped-def]
        nonlocal lines
        lines += event == "line"
        return local

    def run() -> None:
        sys.settrace(lambda f, e, a: local if f.f_code.co_filename == ins.__file__ else None)
        fn()

    thread = threading.Thread(target=run)
    thread.start()
    thread.join()
    return lines


# about twice today's 7.6M and 12.3M lines. Ten times the minimality budget gives 64M and 100M,
# a linear scan in the edge ordering about 500M
CAP_FILE, CAP_FUNCTION = 15_000_000, 25_000_000


def test_cycles_work_10k_functions_30k_edges() -> None:
    fns = synth()
    g = get_gnn().build_graph(fns)
    for level, cap in (("file", CAP_FILE), ("function", CAP_FUNCTION)):
        found: list = []  # type: ignore[type-arg]
        lines = count_lines(
            partial(lambda out, lv: out.extend(ins.cycles(g, level=lv)), found, level)
        )
        print(f"insights cycles({level}): {lines} lines (limit {cap})")
        assert found and 0 < lines < cap


def family() -> list[ParsedFunction]:
    """6000 near clones of one body."""
    shapes = [
        "x = a.f(b, 1)", "if a > 1: b = c", "for q in a: q()", "y = [i for i in a if i]",
        "z = {1: a, 2: -b}", "with a as w: w.x += 1", "v = not a or b and c", "del a.b[c]",
        "assert a is None, b % 2", "d = a[1:2] ** 3", "t = lambda u: u or ~u", "raise E(a) from b",
    ]  # fmt: skip
    rnd = random.Random(1)
    base = ["    " + rnd.choice(shapes) for _ in range(30)]
    near = []
    for i in range(6000):
        body = list(base)
        body[rnd.randrange(30)] = "    " + " ".join(rnd.choice("+-*/.,") for _ in range(9))
        src = f"def fn{i}(a, b, c):\n" + "\n".join(body)
        near.append(ParsedFunction(str(i), f"m{i}.py", "python", f"fn{i}", 1, 31, src))
    return near


def count_comparisons(fns: list[ParsedFunction]) -> tuple[int, int, list]:  # type: ignore[type-arg]
    """(exact comparisons, distinct LSH candidate pairs of the leaders, clone groups).

    Watches the `jaccard` closure inside clones() and fails if any pair reaches it twice.
    """
    pairs: list[np.ndarray] = []
    candidates = 0

    def watch(frame, event, arg):  # type: ignore[no-untyped-def]
        nonlocal candidates
        code = frame.f_code
        if event != "call" or code.co_name != "jaccard" or code.co_filename != ins.__file__:
            return
        i, others = frame.f_locals["i"], frame.f_locals["others"]
        mine = np.unique(np.concatenate(frame.f_back.f_locals["shared"][i]))
        assert np.isin(others, mine).all()
        candidates += len(mine) - 1  # without the leader itself
        pairs.append(np.minimum(others, i) * len(fns) + np.maximum(others, i))

    previous = sys.getprofile()
    sys.setprofile(watch)
    try:
        groups = ins.clones(fns)
    finally:
        sys.setprofile(previous)
    seen = np.concatenate(pairs)  # empty list raises: jaccard was renamed, fix the watcher
    assert len(np.unique(seen)) == len(seen), "a pair was compared more than once"
    return len(seen), candidates, groups


def test_clones_perf_large_near_clone_family() -> None:
    count, candidates, groups = count_comparisons(family())
    print(f"insights clones(family): {count} comparisons of {candidates} candidate pairs")
    assert count <= candidates
    assert sum(len(g["members"]) for g in groups) > 5000  # no bucket cap: (nearly) all grouped


def star() -> list[ParsedFunction]:
    """6000 loose variants of one body.

    Most variants are alike enough to be LSH candidates but not clones, the worst case for the
    exact comparison.
    """
    words = "if for while return and or not in is None True False def class with try pass break"
    ops = list("+-*/%&|^<>=~!.,:;?@") + [*words.split(), "yield", "lambda"]
    rnd = random.Random(1)
    template = [rnd.choice(ops) + " x " for _ in range(300)]
    loose = []
    for k in range(6000):
        toks = [t if rnd.random() > 0.03 else rnd.choice(ops) + " x " for t in template]
        src = "def f():\n" + "".join(
            "    " + "".join(toks[i : i + 10]) + "\n" for i in range(0, 300, 10)
        )
        loose.append(ParsedFunction(str(k), f"m{k}.py", "python", f"f{k}", 1, 31, src))
    return loose


def test_cycles_perf_40k_node_component() -> None:
    n = 40_000
    ring = [(i, (i + step) % n, 1.0) for step in (1, 2) for i in range(n)]
    chords = [((i * 7919) % n, (i * 104729 + 1) % n, 1.0) for i in range(n)]
    edges = list({e[:2]: e for e in ring + chords if e[0] != e[1]}.values())
    fas = ins._els_back_edges(n, edges)
    out, minimal = timed("prune_fas(40k)", lambda: ins._prune_fas(n, edges, fas), 10)
    assert not minimal and 0 < len(out) <= len(fas)


def test_clones_perf_loose_variants() -> None:
    count, candidates, _ = count_comparisons(star())
    print(f"insights clones(star): {count} comparisons of {candidates} candidate pairs")
    assert count <= candidates
    assert count < 30_000  # ~11k now; ~480k when every LSH candidate got the exact comparison
