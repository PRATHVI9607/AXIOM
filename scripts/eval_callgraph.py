#!/usr/bin/env python3
"""Call-graph benchmark: Python CALLS and REF edges on AXIOM, click and requests vs jedi."""

from __future__ import annotations

import argparse
import ast
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

import jedi
import yaml

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]

from eval_corpus import checkout  # noqa: E402

from axiom.cli import load_project  # noqa: E402
from axiom.services.gnn_service import CALLS, REF  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
EXTERNAL = ("click", "requests")
MIN_EXACT, MIN_DEFAULT, MIN_REF = 0.98, 0.95, 0.95  # precision
# Recall of (default CALLS graph, REF edges): a little under what was measured, so a change
# that silently drops edges fails. AXIOM's own floors allow for its code changing.
MIN_RECALL = {"axiom": (0.87, 0.68), "click": (0.72, 0.73), "requests": (0.71, 0.54)}
ROWS = ("exact", "import", "guess", "default", "all", "ref")
Pairs = set[tuple[str, str]]


def oracle(root: Path, functions: list[Any]) -> tuple[Pairs, Pairs]:
    """(caller id, callee id) pairs jedi resolves: for calls, and for functions merely named."""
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
            try:
                defs = script.goto(line, col + 1, follow_imports=True)
            except Exception as exc:  # jedi internal errors: the site stays out of the truth set
                print(f"jedi failed at {path}:{line}: {exc!r}", file=sys.stderr)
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
    return calls, refs


def measure(root: Path) -> dict[str, tuple[int, int, float, float]]:
    """Row name -> (edges, true positives, precision, recall) for the Python edges."""
    functions, graph = load_project(root)
    functions = [f for f in functions if f.language == "python"]
    ids = {f.id for f in functions}
    edges = {(e.source, e.target): e for e in graph.call_edges() if e.source in ids}
    calls, refs = oracle(root, functions)
    out = {}
    for row in ROWS:
        keep = {"default": ("exact", "import"), "all": ("exact", "import", "guess")}.get(
            row, (row,)
        )
        if row == "ref":
            found = {k for k, e in edges.items() if e.type == REF}
            truth = refs - calls  # a pair that also calls is one CALLS edge
        else:
            found = {k for k, e in edges.items() if e.type == CALLS and e.confidence in keep}
            truth = calls
        tp = len(found & truth)
        out[row] = (len(found), tp, tp / len(found) if found else 1.0, tp / max(len(truth), 1))
    return out


def main(argv: list[str] | None = None) -> int:
    """Print the table; exit 1 when a precision or recall gate fails."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--cache", type=Path, default=ROOT / ".axiom" / "corpus")
    args = ap.parse_args(argv)
    specs = yaml.safe_load((ROOT / "eval" / "corpus.yaml").read_text())["repos"]
    repos = {"axiom": ROOT}
    repos |= {n: checkout(n, specs[n], args.cache.resolve()) for n in EXTERNAL}

    failed = []
    print(f"{'repo':10}{'edges kind':12}{'edges':>7}{'TP':>7}{'precision':>11}{'recall':>9}")
    for name, root in repos.items():
        result = measure(root.resolve())
        for row, (n, tp, precision, recall) in result.items():
            print(f"{name:10}{row:12}{n:7}{tp:7}{precision:11.3f}{recall:9.3f}")
        for row, floor in (("exact", MIN_EXACT), ("default", MIN_DEFAULT), ("ref", MIN_REF)):
            if result[row][2] < floor:
                failed.append(f"{name}: {row} precision {result[row][2]:.3f} < {floor}")
        for row, floor in zip(("default", "ref"), MIN_RECALL[name], strict=True):
            if result[row][3] < floor:
                failed.append(f"{name}: {row} recall {result[row][3]:.3f} < {floor}")
    for line in failed:
        print(f"FAIL {line}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
