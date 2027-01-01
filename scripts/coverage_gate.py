"""Fail when a security-relevant module's line and branch coverage drops below its own minimum.

Usage: `coverage json -o coverage.json && python scripts/coverage_gate.py coverage.json`.
The total is gated by `pytest --cov-fail-under`; a large total can hide one untested module.
"""

from __future__ import annotations

import json
import sys

# Set just below what the suite reaches on Linux with SQLite; raise, never lower.
MINIMUM = {
    "axiom/api/auth.py": 94,
    "axiom/api/deps.py": 92,
    "axiom/api/fs.py": 88,
    "axiom/api/projects.py": 92,
    "axiom/core/config.py": 95,
    "axiom/core/database.py": 77,  # the rest is for PostgreSQL and Windows
    "axiom/core/safe_open.py": 80,  # the rest is for Windows and kernels without openat2
    "axiom/core/sandbox.py": 80,  # depends on the Landlock version of the kernel
    "axiom/core/security.py": 91,
    "axiom/main.py": 94,
    "axiom/migrations/versions/0001_initial_schema.py": 66,  # downgrades are not run
    "axiom/migrations/versions/0002_graph_snapshots_patch_diff.py": 72,
    "axiom/services/ebpf_service.py": 94,
    "axiom/services/vector_store.py": 72,  # the rest needs a Chroma server
    "axiom/workers/ebpf_worker.py": 92,
}
MIGRATIONS, MIGRATION_MINIMUM = "axiom/migrations/versions/", 95  # of each one not named above


def failures(files: dict[str, dict[str, dict[str, float]]]) -> list[str]:
    """One message per module that is missing from the report or below its minimum."""
    out = []
    later = {n: MIGRATION_MINIMUM for n in files if n.startswith(MIGRATIONS)}
    for name, low in (later | MINIMUM).items():
        entry = files.get(name)
        got = entry["summary"]["percent_covered"] if entry else None
        if got is None:
            out.append(f"{name}: not measured")
        elif got < low:
            out.append(f"{name}: {got:.1f}% < {low}%")
    return out


def main(path: str) -> int:
    """Print the failures of the JSON report at `path`; 1 if there are any."""
    with open(path, encoding="utf-8") as fh:
        report = json.load(fh)
    if not report["meta"]["branch_coverage"]:
        print("error: the report has no branch coverage", file=sys.stderr)
        return 1
    bad = failures(report["files"])
    print("\n".join(bad) or f"coverage gate: {len(MINIMUM)} modules ok")
    return bool(bad)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
