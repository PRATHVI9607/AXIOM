#!/usr/bin/env python3
"""JS/TS call-graph benchmark: CALLS edges vs what ran while each repo's own tests ran.

express, koa and commander are the tuning repos; ky and zod are held out (chosen before any run,
never used to write a rule). Recall is over the runtime pairs of `scripts/trace_calls_js.py`.
`precision` counts an edge only when it ran (untested paths count against it: a lower bound);
`precision_or_tsc` also counts calls the TypeScript compiler resolves (`--record-oracle`). `--typescript DIR` measures the boosted tier."""

from __future__ import annotations

import argparse
import gzip
import json
import os
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

import yaml

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]

from eval_corpus import checkout  # noqa: E402
from evalcommon import ci, wilson  # noqa: E402

from axiom.cli import load_project  # noqa: E402
from axiom.core.config import get_settings  # noqa: E402
from axiom.services import ts_provider  # noqa: E402
from axiom.services.ast_service import collect_source_files  # noqa: E402
from axiom.services.gnn_service import CALLS, REF  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
TRACES = ROOT / "eval" / "callgraph_traces"
DEV = ("express", "koa", "commander")
SEEN = ("ky", "zod", "hono", "pino")  # held out once; their edges have since been read
HELD_OUT = ("immer", "fastify")
Pairs = set[tuple[str, str]]


def pairs(root: Path, functions: list[Any], path: Path) -> Pairs:
    """(caller id, callee id) of a recorded [file, line, file, first, last] list."""
    by_file: dict[str, list[Any]] = defaultdict(list)
    for f in functions:
        by_file[Path(f.file_path).relative_to(root).as_posix()].append(f)
    out: Pairs = set()
    for rel, line, into, first, last in json.loads(gzip.decompress(path.read_bytes()))["calls"]:
        owners = [f for f in by_file.get(rel, []) if f.start_line <= line <= f.end_line]
        hits = [f for f in by_file.get(into, []) if f.end_line == last]
        if not owners or not hits:
            continue  # module level, or a function that is not a graph node
        src = max(owners, key=lambda f: f.start_line)
        dst = min(hits, key=lambda f: abs(f.start_line - first))
        if src.id != dst.id and abs(dst.start_line - first) <= 2:
            out.add((src.id, dst.id))
    return out


def record_oracle(root: Path, name: str, typescript: Path) -> None:
    """Save what the compiler resolves in `root` (best with its dependencies installed)."""
    files = [str(Path(p).resolve()) for p in collect_source_files(str(root))]
    calls = {
        (
            Path(path).relative_to(root).as_posix(),
            line,
            Path(into).relative_to(root).as_posix(),
            first,
            last,
        )
        for path, found in ts_provider.resolve_calls(files, typescript).items()
        for line, _, into, first, last in found
    }
    payload = gzip.compress(json.dumps({"calls": sorted(calls)}).encode(), mtime=0)
    (TRACES / f"{name}.tsc.json.gz").write_bytes(payload)
    print(f"{name}: {len(calls)} compiler-resolved calls")


def measure(root: Path, name: str) -> dict[str, tuple[int, int]]:
    """Metric -> (hits, total) for one repository."""
    functions, graph = load_project(root)
    functions = [f for f in functions if f.language in ("javascript", "typescript")]
    ids = {f.id for f in functions}
    edges = [e for e in graph.call_edges() if e.source in ids]
    default = {(e.source, e.target) for e in edges if e.type == CALLS and e.confidence != "guess"}
    every = {(e.source, e.target) for e in edges if e.type == CALLS}
    linked = every | {(e.source, e.target) for e in edges if e.type == REF}
    ran = pairs(root, functions, TRACES / f"{name}.js.json.gz")
    oracle = TRACES / f"{name}.tsc.json.gz"
    proven = ran | (pairs(root, functions, oracle) if oracle.is_file() else set())
    return {
        "recall": (len(default & ran), len(ran)),
        "recall_all": (len(every & ran), len(ran)),
        "recall_any_edge": (len(linked & ran), len(ran)),
        "precision": (len(default & ran), len(default)),
        "precision_all": (len(every & ran), len(every)),
        "precision_or_tsc": (len(default & proven), len(default)),
    }


def text(k: int, n: int, bounds: tuple[float, float]) -> str:
    return f"{k / max(n, 1):.3f} [{bounds[0]:.3f}-{bounds[1]:.3f}] {k}/{n}"


def main(argv: list[str] | None = None) -> int:
    """Print the table; exit 1 when a floor of `--gate` fails."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--cache", type=Path, default=ROOT / ".axiom" / "corpus")
    ap.add_argument("--typescript", type=Path, help="typescript package dir: boosted tier")
    ap.add_argument("--record-oracle", type=Path, metavar="REPOS", help="dir of installed repos")
    ap.add_argument("--json", type=Path, help="also write the numbers here")
    ap.add_argument("--gate", action="store_true", help="fail below the floors in the yaml")
    args = ap.parse_args(argv)
    spec = yaml.safe_load((ROOT / "eval" / "callgraph" / "js_repos.yaml").read_text())
    if args.record_oracle:
        for name in spec["repos"]:
            record_oracle((args.record_oracle / name).resolve(), name, args.typescript.resolve())
        return 0
    os.environ["AXIOM_TYPESCRIPT"] = str(args.typescript.resolve()) if args.typescript else ""
    get_settings.cache_clear()

    results = {}
    for name, repo in spec["repos"].items():
        root = checkout(name, repo, args.cache.resolve()).resolve()
        results[name] = measure(root, name)
    failed = []
    summary: dict[str, Any] = {"tier": "boosted" if args.typescript else "base", "repos": results}
    for name, row in results.items():
        for metric, (k, n) in row.items():
            held = " (held-out)" if name in HELD_OUT else ""
            print(f"{name + held:18}{metric:17}{text(k, n, wilson(k, n))}")
        for metric, floor in spec["repos"][name].get("floors", {}).items():
            k, n = row[metric]
            if args.gate and not args.typescript and k < floor * n:
                failed.append(f"{name}: {metric} {k / max(n, 1):.3f} < {floor}")
    for group, names in (("dev", DEV), ("seen", SEEN), ("held-out", HELD_OUT)):
        for metric in next(iter(results.values())):
            clusters = [results[n][metric] for n in names]
            k, n = (sum(c[i] for c in clusters) for i in (0, 1))
            summary.setdefault(group, {})[metric] = [k, n, *ci(clusters)]
            print(f"{group + ' pooled':18}{metric:17}{text(k, n, ci(clusters))}")
    if args.json:
        args.json.write_text(json.dumps(summary, indent=1) + "\n")
    for line in failed:
        print(f"FAIL {line}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
