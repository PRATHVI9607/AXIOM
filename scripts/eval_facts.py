#!/usr/bin/env python3
# Check that a fact store states exactly what the graph holds, on the corpus and Django.
"""Compare the fact store with the intent graph on pinned repos.

The comparison reads raw facts and raw graph fields, not `graph_edges`, and counts
multisets, so a lost, extra or duplicated fact shows. Writes `eval/facts/equivalence.json`.

    python scripts/eval_facts.py
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

from eval_corpus import _git, checkout  # noqa: E402

from axiom.cli import load_project  # noqa: E402
from axiom.facts.build import build_store  # noqa: E402
from axiom.facts.providers import BUILTIN  # noqa: E402
from axiom.facts.store import FactStore  # noqa: E402
from axiom.services.ast_service import ParsedFunction  # noqa: E402
from axiom.services.gnn_service import IntentGraph  # noqa: E402

# not part of eval/corpus.yaml: the large repository the store is sized on
DJANGO = {
    "url": "https://github.com/django/django",
    "commit": "111c0b3e3219e12a39761665cc67803d34457619",
}
_EDGE_KIND = {"CALLS": "calls", "REF": "refs", "DATA_FLOWS_TO": "flows"}


def mismatches(
    functions: Sequence[ParsedFunction], graph: IntentGraph, store: FactStore
) -> list[str]:
    """Names of the relations in which `store` differs from `graph` and `functions`."""
    nodes = graph.nodes
    want: dict[str, Counter[Any]] = {
        "edges": Counter(
            (_EDGE_KIND[e.type], e.source, e.target, e.confidence, e.weight)
            for e in graph.edges
            if e.type in _EDGE_KIND and e.source in nodes and e.target in nodes
        ),
        "signals": Counter((i, s) for i, n in nodes.items() for s in n.features["signals"]),
        "taint": Counter(
            (i, kind, source)
            for i, n in nodes.items()
            for kind, source in n.features.get("taint", {}).items()
        ),
        "defines": Counter((fn.file_path, fn.id) for fn in functions),
        "imports": Counter(
            {(fn.file_path, k, v) for fn in functions for k, v in fn.imports.items()}
        ),
    }
    flows = store.by_kind("flows")
    got: dict[str, Counter[Any]] = {
        "edges": Counter(
            (f.kind, f.subject, f.object, f.confidence, f.attr("weight"))
            for f in [*store.by_kind("calls"), *store.by_kind("refs"), *flows]
            if f.attr("source") is None
        ),
        "signals": Counter((f.subject, f.object) for f in store.by_kind("spec")),
        "taint": Counter(
            (f.subject, f.object, f.attr("source")) for f in flows if f.attr("source") is not None
        ),
        "defines": Counter((f.subject, f.object) for f in store.by_kind("defines")),
        "imports": Counter((f.subject, f.attr("name"), f.object) for f in store.by_kind("imports")),
    }
    return [name for name in want if want[name] != got[name]]


def main() -> int:
    """Run every repo, write the report, and exit 1 on any mismatch."""
    repos = yaml.safe_load((ROOT / "eval" / "corpus.yaml").read_text(encoding="utf-8"))["repos"]
    cache = Path.home() / ".cache" / "axiom-eval"
    versions = {p.name: p.version() for p in BUILTIN}
    report: dict[str, dict[str, Any]] = {}
    for name, spec in {**repos, "django": DJANGO}.items():
        path = checkout(name, spec, cache)
        functions, graph = load_project(path, use_cache=False)
        built = build_store(functions, graph)
        # checked after a JSON round trip: what a reader of a snapshot would see
        store = FactStore.from_dict(json.loads(json.dumps(built.to_dict())), versions)
        report[name] = {
            "commit": _git("rev-parse", "HEAD", cwd=path),
            "functions": len(functions),
            "facts": len(store),
            "skipped": store.skipped,
            "mismatches": mismatches(functions, graph, store),
        }
        print(f"{name:22} facts={len(store):7} mismatches={report[name]['mismatches']}", flush=True)
    out = ROOT / "eval" / "facts" / "equivalence.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return 1 if any(r["mismatches"] for r in report.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
