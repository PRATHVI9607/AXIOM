# Single-CPU benchmark: runs `axiom check --format json` per corpus repo under taskset -c 0.
"""Usage: bench.py [--corpus DIR] [--out DIR] [repo ...]. Prints wall + CPU time per repo."""

from __future__ import annotations

import argparse
import json
import resource
import subprocess
import sys
import time
from pathlib import Path

REPOS = ["click", "requests", "express", "DSVW", "dvna", "Vulnerable-Flask-App", "django"]
AXIOM = Path(sys.executable).with_name("axiom")


def run_repo(repo: Path, out: Path) -> tuple[float, float]:
    """Run one check on CPU 0; return (wall_s, cpu_s) and write findings JSON to `out`."""
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    t0 = time.perf_counter()
    proc = subprocess.run(
        ["taskset", "-c", "0", str(AXIOM), "check", str(repo), "--format", "json"],
        capture_output=True,
        text=True,
    )
    wall = time.perf_counter() - t0
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu = (after.ru_utime - before.ru_utime) + (after.ru_stime - before.ru_stime)
    out.write_text(proc.stdout)
    return wall, cpu


def main() -> None:
    """Benchmark each repo and print a table."""
    ap = argparse.ArgumentParser()
    ap.add_argument("repos", nargs="*", default=REPOS)
    ap.add_argument("--corpus", default="/tmp/claude-1000/corpus")
    ap.add_argument("--out", default="/tmp/claude-1000/bench/out")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    print(f"{'repo':24}{'wall_s':>8}{'cpu_s':>8}")
    for name in a.repos:
        wall, cpu = run_repo(Path(a.corpus) / name, out / f"{name}.json")
        print(f"{name:24}{wall:8.2f}{cpu:8.2f}")
        json.loads((out / f"{name}.json").read_text() or "{}")  # fail loudly on bad output


if __name__ == "__main__":
    main()
