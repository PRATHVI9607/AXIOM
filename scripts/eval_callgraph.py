#!/usr/bin/env python3
"""Call-graph benchmark: Python CALLS edges on AXIOM, click and requests vs jedi as oracle."""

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

ROOT = Path(__file__).resolve().parents[1]
EXTERNAL = ("click", "requests")
MIN_EXACT, MIN_DEFAULT = 0.98, 0.95
ROWS = ("exact", "import", "guess", "default", "all")


def oracle(root: Path, functions: list[Any]) -> set[tuple[str, str]]:
    """(caller id, callee id) pairs jedi resolves for every call expression."""
    by_file: dict[str, list[Any]] = defaultdict(list)
    for f in functions:
        by_file[f.file_path].append(f)

    def owner(path: str, line: int) -> Any | None:
        hits = [f for f in by_file.get(path, []) if f.start_line <= line <= f.end_line]
        return max(hits, key=lambda f: f.start_line, default=None)

    # Only the repo itself: an installed copy of it in this interpreter must not win imports.
    sys_path = [str(p) for p in (root, root / "src") if p.is_dir()]
    project = jedi.Project(str(root), sys_path=sys_path)
    truth: set[tuple[str, str]] = set()
    for path in by_file:
        try:
            code = Path(path).read_text(encoding="utf-8")
            tree = ast.parse(code)
        except (SyntaxError, UnicodeDecodeError, OSError):
            continue
        script = jedi.Script(code, path=path, project=project)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fn = node.func
            if isinstance(fn, ast.Name):
                line, col = fn.lineno, fn.col_offset
            elif isinstance(fn, ast.Attribute):
                line, col = fn.end_lineno or fn.lineno, (fn.end_col_offset or 0) - len(fn.attr)
            else:
                continue
            src = owner(path, line)
            if src is None:
                continue
            try:
                defs = script.goto(line, col + 1, follow_imports=True)
            except Exception as exc:  # jedi internal errors: the site stays out of the truth set
                print(f"jedi failed at {path}:{line}: {exc!r}", file=sys.stderr)
                continue
            for d in defs:
                if d.module_path and d.line and d.type == "class":  # calling it runs __init__
                    truth.update(
                        (src.id, f.id)
                        for f in by_file.get(str(d.module_path), [])
                        if f.qualified_name.endswith(f"{d.name}.__init__") and f.id != src.id
                    )
                elif d.module_path and d.line:
                    dst = owner(str(d.module_path), d.line)
                    if dst and dst.function_name == d.name and dst.id != src.id:
                        truth.add((src.id, dst.id))
    return truth


def measure(root: Path) -> dict[str, tuple[int, int, float, float]]:
    """Row name -> (edges, true positives, precision, recall) for the Python call edges."""
    functions, graph = load_project(root)
    functions = [f for f in functions if f.language == "python"]
    ids = {f.id for f in functions}
    conf = {
        (e.source, e.target): e.confidence for e in graph.call_edges(refs=False) if e.source in ids
    }
    truth = oracle(root, functions)
    out = {}
    for row in ROWS:
        keep = {"default": ("exact", "import"), "all": ("exact", "import", "guess")}.get(
            row, (row,)
        )
        edges = {k for k, c in conf.items() if c in keep}
        tp = len(edges & truth)
        out[row] = (len(edges), tp, tp / len(edges) if edges else 1.0, tp / max(len(truth), 1))
    return out


def main(argv: list[str] | None = None) -> int:
    """Print the table; exit 1 when an exact or default-graph precision gate fails."""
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
        for row, floor in (("exact", MIN_EXACT), ("default", MIN_DEFAULT)):
            if result[row][2] < floor:
                failed.append(f"{name}: {row} precision {result[row][2]:.3f} < {floor}")
    for line in failed:
        print(f"FAIL {line}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
