#!/usr/bin/env python3
"""Call-graph benchmark: Python CALLS and REF edges vs jedi and, with --traces, vs what ran.

AXIOM, click and requests are the tuning repos; --held-out adds httpx and rich, which no rule
was written against. A runtime trace (`scripts/trace_calls.py`, one `<repo>.json` per repo)
also proves edges jedi cannot see, such as methods of pytest fixtures."""

from __future__ import annotations

import argparse
import ast
import gzip
import json
import math
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

import jedi
import parso.cache
import yaml

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]

from eval_corpus import checkout  # noqa: E402

from axiom.cli import load_project  # noqa: E402
from axiom.services.gnn_service import CALLS, REF, Use  # noqa: E402

# parso drops cache entries older than 10 minutes once it holds 600 files; jedi still reads them
# and raises, which silently shrank the truth set on large repos. One batch run: keep them all.
parso.cache._CACHED_SIZE_TRIGGER = sys.maxsize

ROOT = Path(__file__).resolve().parents[1]
# recorded at the pinned click and requests commits; re-record when those pins move
TRACES = ROOT / "eval" / "callgraph_traces"
EXTERNAL = ("click", "requests")
HELD_OUT = {  # never used to write or tune a resolution rule
    "httpx": ("https://github.com/encode/httpx", "c894c553dbbc6ecc25843d9ea8159a1e826f01d3"),
    "rich": ("https://github.com/Textualize/rich", "6ac483cbea39cab124dfd3483bba70ffafb71050"),
}
MIN_EXACT, MIN_DEFAULT, MIN_REF = 0.98, 0.95, 0.95  # precision
# Recall of (default CALLS graph, REF edges): a little under what was measured, so a change
# that silently drops edges fails. AXIOM's own floors allow for its code changing.
MIN_RECALL = {"axiom": (0.85, 0.68), "click": (0.86, 0.69), "requests": (0.83, 0.51)}
MAX_JEDI_ERRORS = 0.02  # share of sites; more and the truth set is too biased to judge by
ROWS = ("exact", "import", "flow", "may", "guess", "default", "all", "implicit", "ref")
DEFAULT = ("exact", "import", "flow")
Pairs = set[tuple[str, str]]


def wilson(hit: int, n: int) -> tuple[float, float]:
    """95% Wilson interval of hit/n."""
    if not n:
        return 0.0, 1.0
    z = 1.959964
    p, d = hit / n, 1 + z * z / n
    mid, half = p + z * z / 2 / n, z * math.sqrt(p * (1 - p) / n + z * z / 4 / n / n)
    return (mid - half) / d, (mid + half) / d


def runtime(root: Path, functions: list[Any], path: Path) -> tuple[Pairs, Pairs]:
    """(observed calls at call sites, every pair seen running directly) of a trace file."""
    by_file: dict[str, list[Any]] = defaultdict(list)
    for f in functions:
        by_file[Path(f.file_path).relative_to(root).as_posix()].append(f)

    def owner(rel: str, line: int) -> Any | None:
        hits = [f for f in by_file.get(rel, []) if f.start_line <= line <= f.end_line]
        return max(hits, key=lambda f: f.start_line, default=None)

    def target(rel: str, first: int, name: str) -> Any | None:
        # a code object starts at its first decorator
        hits = [
            f
            for f in by_file.get(rel, [])
            if f.function_name == name and (f.decorator_line or f.start_line) <= first <= f.end_line
        ]
        return min(hits, key=lambda f: abs(f.start_line - first), default=None)

    raw = path.read_bytes()
    data = json.loads(gzip.decompress(raw) if path.suffix == ".gz" else raw)
    seen: Pairs = set()
    for (rel, _, _, line), targets in data["calls"]:
        src = owner(rel, line)
        for t in targets:
            dst = target(*t)
            if src and dst and src.id != dst.id:
                seen.add((src.id, dst.id))
    ran = set(seen)
    for rel, line, _, *t in data["direct"]:
        src, dst = owner(rel, line), target(*t)
        if src and dst and src.id != dst.id:
            ran.add((src.id, dst.id))
    return seen, ran


def oracle(root: Path, functions: list[Any]) -> tuple[Pairs, Pairs, int, int]:
    """(caller id, callee id) pairs jedi resolves, for calls and for functions merely named,
    then the number of sites asked and of those jedi raised on."""
    by_file: dict[str, list[Any]] = defaultdict(list)
    for f in functions:
        by_file[f.file_path].append(f)
    names = {f.function_name for f in functions}

    def owner(path: str, line: int) -> Any | None:
        hits = [f for f in by_file.get(path, []) if f.start_line <= line <= f.end_line]
        return max(hits, key=lambda f: f.start_line, default=None)

    # Only the repo itself: an installed copy of it in this interpreter must not win imports.
    sys_path = [str(p) for p in (root, root / "src") if p.is_dir()]
    project = jedi.Project(str(root), sys_path=sys_path)
    calls: Pairs = set()
    refs: Pairs = set()
    sites = errors = 0
    for path in by_file:
        try:
            code = Path(path).read_text(encoding="utf-8")
            tree = ast.parse(code)
        except (SyntaxError, UnicodeDecodeError, OSError):
            continue
        script = jedi.Script(code, path=path, project=project)
        called = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
        for node in ast.walk(tree):
            if isinstance(node, ast.Name):
                name, line, col = node.id, node.lineno, node.col_offset
            elif isinstance(node, ast.Attribute):
                name = node.attr
                line = node.end_lineno or node.lineno
                col = (node.end_col_offset or 0) - len(name)
            else:
                continue
            is_call = id(node) in called
            if not is_call and (not isinstance(node.ctx, ast.Load) or name not in names):
                continue
            src = owner(path, line)
            if src is None:
                continue
            sites += 1
            try:
                defs = script.goto(line, col + 1, follow_imports=True)
            except Exception as exc:  # jedi internal errors: the site stays out of the truth set
                print(f"jedi failed at {path}:{line}: {exc!r}", file=sys.stderr)
                errors += 1
                continue
            truth = calls if is_call else refs
            for d in defs:
                if not (d.module_path and d.line):
                    continue
                if d.type == "class":
                    if not is_call:
                        continue
                    cls = (d.full_name or "")[len(d.module_name) + 1 :]  # calling runs __init__
                    truth.update(
                        (src.id, f.id)
                        for f in by_file.get(str(d.module_path), [])
                        if f.qualified_name == f"{cls}.__init__" and f.id != src.id
                    )
                else:
                    dst = owner(str(d.module_path), d.line)
                    if dst and dst.function_name == d.name and dst.id != src.id:
                        truth.add((src.id, dst.id))
    return calls, refs, sites, errors


def measure(root: Path, trace: Path | None = None) -> tuple[dict[str, dict[str, Any]], int, int]:
    """Row name -> edges, true positives, precision, recall (against jedi) and, with a trace,
    proven (jedi or runtime) and runtime recall; then the oracle's site and error counts."""
    functions, graph = load_project(root)
    functions = [f for f in functions if f.language == "python"]
    ids = {f.id for f in functions}
    edges = {(e.source, e.target): e for e in graph.call_edges(Use.VIEW) if e.source in ids}
    calls, refs, sites, errors = oracle(root, functions)
    by_id = {f.id: f for f in functions}
    getters = {f.id for f in functions if any("property" in d for d in f.decorators)}
    reads = {(s, t) for s, t in refs if t in getters}  # reading a property runs it
    calls, refs = calls | reads, refs - reads
    # `for x in y` runs `__iter__` without writing it. jedi answers for written names only, so
    # it can judge no such edge; a trace can. They are listed in the row `implicit`.
    silent = {
        (s, t)
        for s, t in edges
        if (name := by_id[t].function_name).startswith("__")
        and name != "__init__"
        and name not in by_id[s].source_text
    }
    observed, ran = runtime(root, functions, trace) if trace else (set(), set())
    out = {}
    for row in ROWS:
        keep = {"default": DEFAULT, "all": (*DEFAULT, "may", "guess")}.get(row, (row,))
        if row == "implicit":
            found = {k for k, e in edges.items() if e.type == CALLS and k in silent}
            truth = calls | silent  # unjudged: shown as proven only by what ran
        elif row == "ref":
            # the proven graph: the view shows a pair once, as the inferred call it also is
            found = {
                (e.source, e.target)
                for e in graph.call_edges(Use.RISK)
                if e.type == REF and e.source in ids
            }
            truth = refs - calls  # a pair that also calls is one CALLS edge
        else:
            found = {k for k, e in edges.items() if e.type == CALLS and e.confidence in keep}
            truth = calls
        tp = len((found - silent) & truth)
        proven = len(found & ((truth - silent) | ran))
        out[row] = {
            "edges": len(found),
            "tp": tp,
            "truth": len(truth),
            "judged": (judged := len(found - silent)),
            "precision": tp / judged if judged else 1.0,
            "recall": tp / max(len(truth), 1),
        }
        if trace:
            out[row] |= {"proven": proven, "seen": len(observed)}
            out[row]["seen_hit"] = len(found & observed) if row != "ref" else 0
    return out, sites, errors


def show(name: str, result: dict[str, dict[str, Any]]) -> None:
    """One table line per edge kind, with Wilson intervals."""

    def cell(hit: int, n: int) -> str:
        lo, hi = wilson(hit, n)
        return f"{hit / max(n, 1):.3f} [{lo:.3f}-{hi:.3f}]"

    for row, r in result.items():
        line = f"{name:16}{row:8}{r['edges']:6}  P {cell(r['tp'], r['judged'])}"
        line += f"  R {cell(r['tp'], r['truth'])}"
        if "proven" in r:
            line += f"  P+run {cell(r['proven'], r['edges'])}"
            if row != "ref":
                line += f"  R-run {cell(r['seen_hit'], r['seen'])}"
        print(line)


def main(argv: list[str] | None = None) -> int:
    """Print the table; exit 1 when a precision, recall or oracle-error gate fails."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--cache", type=Path, default=ROOT / ".axiom" / "corpus")
    ap.add_argument(
        "--traces", type=Path, default=TRACES, help="directory of <repo>.json[.gz] runtime traces"
    )
    ap.add_argument("--held-out", action="store_true", help="also measure httpx and rich")
    args = ap.parse_args(argv)
    specs = yaml.safe_load((ROOT / "eval" / "corpus.yaml").read_text())["repos"]
    repos = {"axiom": ROOT}
    repos |= {n: checkout(n, specs[n], args.cache.resolve()) for n in EXTERNAL}

    if args.held_out:
        for name, (url, commit) in HELD_OUT.items():
            repos[name] = checkout(name, {"url": url, "commit": commit}, args.cache.resolve())

    failed = []
    for name, root in repos.items():
        files = (args.traces / f"{name}.json{ext}" for ext in ("", ".gz"))
        trace = next((f for f in files if f.is_file()), None)
        result, sites, errors = measure(root.resolve(), trace)
        show(f"{name}{' (held-out)' if name in HELD_OUT else ''}", result)
        print(f"{name:16}jedi errors: {errors} of {sites} sites")
        if errors > MAX_JEDI_ERRORS * sites:
            failed.append(f"{name}: jedi raised on {errors}/{sites} sites > {MAX_JEDI_ERRORS:.0%}")
        if name in HELD_OUT:
            continue  # reported, never gated: a gate would be something to tune against
        # an edge that ran is right even where jedi cannot follow (pytest fixtures)
        key = "proven" if trace else "tp"
        for row, floor in (("exact", MIN_EXACT), ("default", MIN_DEFAULT), ("ref", MIN_REF)):
            # jedi does not follow function values, so only a trace can judge `flow` edges
            judged = ("exact", "import") if row == "default" and not trace else (row,)
            edges = sum(result[r]["edges" if trace else "judged"] for r in judged)
            precision = sum(result[r][key] for r in judged) / max(edges, 1)
            if precision < floor:
                failed.append(f"{name}: {row} precision {precision:.3f} < {floor}")
        for row, floor in zip(("default", "ref"), MIN_RECALL[name], strict=True):
            if result[row]["recall"] < floor:
                failed.append(f"{name}: {row} recall {result[row]['recall']:.3f} < {floor}")
    for line in failed:
        print(f"FAIL {line}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
