# Build the unified relation graph of a repository and print a sample to inspect by hand.
"""python scripts/eval_relations.py REPO [--sample 30] [--seed 0]"""

from __future__ import annotations

import argparse
import random
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from axiom.cli import is_test_path  # noqa: E402
from axiom.services.ast_service import (  # noqa: E402
    ASTParser,
    ParseError,
    collect_source_files,
)
from axiom.services.effects import Program  # noqa: E402
from axiom.services.gnn_service import GNNEngine, IntentGraph  # noqa: E402
from axiom.services.relations import (  # noqa: E402
    dead_artifacts,
    orphan_consumers,
    relations,
)


def load(root: Path) -> tuple[IntentGraph, Program]:
    """The call graph and effect program of the Python files under `root`."""
    parser = ASTParser()
    functions, modules = [], {}
    for file in collect_source_files(str(root), ["python"]):
        try:
            source = Path(file).read_text(encoding="utf-8", errors="replace")
            functions.extend(parser.parse_file(file, source))
        except (ParseError, OSError) as exc:
            print(f"skipped {file}: {exc}", file=sys.stderr)
            continue
        modules[file] = source
    prefix = f"{root}/"
    graph = GNNEngine().build_graph(
        functions, is_test=lambda p: is_test_path(p.removeprefix(prefix))
    )

    def is_test(path: str) -> bool:
        # Django's per-app `tests.py`, which the CLI's rule does not count
        return is_test_path(path) or path.rsplit("/", 1)[-1] == "tests.py"

    return graph, Program(functions, modules, str(root), is_test)


def main() -> int:
    """Print relation counts, a random sample of artifact edges, orphans and dead artifacts."""
    args_parser = argparse.ArgumentParser(description=__doc__)
    args_parser.add_argument("repo", type=Path)
    args_parser.add_argument("--sample", type=int, default=30)
    args_parser.add_argument("--seed", type=int, default=0)
    args = args_parser.parse_args()
    graph, program = load(args.repo.resolve())

    def where(fid: str) -> str:
        f = program.functions[fid]
        rel = f.file_path.removeprefix(f"{program.root}/")
        return f"{f.qualified_name} ({rel}:{f.start_line})"

    edges = relations(graph, program)
    print(Counter(e.kind for e in edges))
    linked = [e for e in edges if e.artifact and e.source in program.functions]
    linked.sort(key=lambda e: (e.artifact, e.source, e.target))
    for e in random.Random(args.seed).sample(linked, min(args.sample, len(linked))):
        print(f"  {e.artifact} {e.confidence}: {where(e.source)} <- {where(e.target)}")
    for title, rows in (
        ("orphan consumers", orphan_consumers(program)),
        ("dead artifacts", dead_artifacts(program)),
    ):
        print(f"{title}: {len({k for k, _ in rows})}")
        shown: set[str] = set()
        for key, fid in rows:
            if key not in shown:
                shown.add(key)
                print(f"  {key}: {where(fid)}")
    print(f"dynamic keys (not walked): {program.dynamic_keys()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
