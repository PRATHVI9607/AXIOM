# Benchmark: `axiom check --format json` per corpus repo, serial/parallel and cold/warm cache.
"""Usage: bench.py [--corpus DIR] [--out DIR] [--jobs N] [repo ...].

Prints wall seconds for four scenarios, once pinned to one CPU (taskset -c 0) and once on all:
  jobs1-cold   --jobs 1 --no-cache      jobs8-cold   --jobs N, empty cache
  jobs8-warm   --jobs N, full cache     warm+touch   --jobs N, cache warm, one file changed

Speed gate against main (django, one CPU, user-space instructions): a warm run and a run after
an edit at most +3%; a cold run without the cache at most +27% and one that fills it at most +38%
(owner's decision, for call-graph recall). The call resolver's links are cached per function
(`axiom/services/resolve_cache.py`) with the names each one looked up, so an edit resolves again
only what it can change. Last measured: warm -13%, body edit -4%, added definition -6%, cold +27%,
fill +38%.

Following function values then raised the cold limits again (owner's decision): over v3.0.2, a cold
run without the cache at most +16% and one that fills it at most +21% (extracting each function's
value-flow facts); warm and edit stay at most +3%, an edit that moves a function value at most +5%.
Last measured: cold +15.8%, fill +20.5%, warm +1.8%, edit +2.6%, value-moving edit +3.8%.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPOS = ["click", "requests", "express", "DSVW", "dvna", "Vulnerable-Flask-App", "django"]
AXIOM = Path(sys.executable).with_name("axiom")


def run(repo: Path, out: Path, cache: Path, extra: list[str], pin: bool) -> float:
    """One `axiom check`; wall seconds. Findings JSON goes to `out`."""
    cmd = [str(AXIOM), "check", str(repo), "--format", "json", *extra]
    env = {"AXIOM_CACHE_DIR": str(cache), "PATH": "/usr/bin:/bin"}
    t0 = time.perf_counter()
    proc = subprocess.run(
        (["taskset", "-c", "0"] if pin else []) + cmd, capture_output=True, text=True, env=env
    )
    wall = time.perf_counter() - t0
    out.write_text(proc.stdout)
    json.loads(proc.stdout or "{}")  # fail loudly on bad output
    return wall


def scenarios(repo: Path, out: Path, jobs: int, pin: bool) -> dict[str, float]:
    """Time the four scenarios; the touched file is restored byte-for-byte afterwards."""
    cache = Path(tempfile.mkdtemp(prefix="axiom-bench-"))
    j = ["--jobs", str(jobs)]
    try:
        res = {"jobs1-cold": run(repo, out, cache, ["--jobs", "1", "--no-cache"], pin)}
        res["jobs8-cold"] = run(repo, out, cache, j, pin)
        res["jobs8-warm"] = run(repo, out, cache, j, pin)
        victim = next(p for p in sorted(repo.rglob("*.py")) if "test" not in p.parts)
        orig = victim.read_bytes()
        try:
            victim.write_bytes(orig + b"\n# axiom-bench\n")
            res["warm+touch"] = run(repo, out, cache, j, pin)
        finally:
            victim.write_bytes(orig)
        return res
    finally:
        shutil.rmtree(cache, ignore_errors=True)


def main() -> None:
    """Benchmark each repo and print a table."""
    ap = argparse.ArgumentParser()
    ap.add_argument("repos", nargs="*", default=REPOS)
    ap.add_argument("--corpus", default="/tmp/claude-1000/corpus")
    ap.add_argument("--out", default="/tmp/claude-1000/bench/out")
    ap.add_argument("--jobs", type=int, default=8)
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    for pin in (True, False):
        print(f"\n{'1 CPU (taskset)' if pin else 'all CPUs'}")
        cols = ["jobs1-cold", "jobs8-cold", "jobs8-warm", "warm+touch"]
        print(f"{'repo':24}" + "".join(f"{c:>12}" for c in cols))
        for name in a.repos:
            r = scenarios(Path(a.corpus) / name, out / f"{name}.json", a.jobs, pin)
            print(f"{name:24}" + "".join(f"{r[c]:12.2f}" for c in cols))


if __name__ == "__main__":
    main()
