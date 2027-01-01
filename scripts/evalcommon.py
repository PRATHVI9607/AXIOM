# Shared helpers of the accuracy benchmarks: intervals, pinned checkouts, result files.
"""Used by scripts/eval_*.py. Nothing here reuses AXIOM's own analysis code."""

from __future__ import annotations

import datetime
import json
import math
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
CACHE = Path.home() / ".cache" / "axiom-eval"

# Pinned snapshots of the dead-code and clone benchmarks (the corpus pins, plus flask).
PINNED = {
    "click": ("https://github.com/pallets/click", "08b803cf32ceb2ae6a772c62d5da42757a897d44"),
    "requests": ("https://github.com/psf/requests", "3c7baaa05ab4aa49cc819ce3a819d260de19c157"),
    "flask": ("https://github.com/pallets/flask", "49943b5a94413a530761350f04e896f76e8d620e"),
}


def wilson(k: float, n: float) -> tuple[float, float]:
    """95% Wilson score interval of the proportion k/n."""
    if n <= 0:
        return 0.0, 1.0
    z, p = 1.96, k / n
    mid = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return max(0.0, mid - half), min(1.0, mid + half)


def ci(clusters: list[tuple[int, int]], rounds: int = 4000) -> tuple[float, float]:
    """95% interval of sum(k)/sum(n) over (k, n) clusters (one per repository).

    Items of one repository are correlated, so repositories are resampled whole. With few or
    identical clusters that bootstrap collapses and claims certainty, so the result is never
    narrower than the Wilson interval of the pooled counts.
    """
    used = [(k, n) for k, n in clusters if n]
    lo, hi = wilson(sum(k for k, _ in used), sum(n for _, n in used))
    if len(used) > 1:
        a = np.array(used, float)
        draws = a[np.random.default_rng(0).integers(len(a), size=(rounds, len(a)))].sum(axis=1)
        low, high = np.quantile(draws[:, 0] / draws[:, 1], [0.025, 0.975])
        lo, hi = min(lo, float(low)), max(hi, float(high))
    return lo, hi


def proportion(k: int, n: int, clusters: list[tuple[int, int]] | None = None) -> dict[str, Any]:
    """{value, lo, hi, k, n}; value is None when there is nothing to measure."""
    lo, hi = ci(clusters or [(k, n)])
    return {"value": k / n if n else None, "lo": lo, "hi": hi, "k": k, "n": n}


def clustered(rows: list[dict[str, Any]], hit: Callable[[dict[str, Any]], bool]) -> dict[str, Any]:
    """The share of `rows` satisfying `hit`, with repositories (row["repo"]) as clusters."""
    by_repo: dict[str, list[int]] = {}
    for r in rows:
        count = by_repo.setdefault(r["repo"], [0, 0])
        count[0] += hit(r)
        count[1] += 1
    pairs = [(k, n) for k, n in by_repo.values()]
    return proportion(sum(k for k, _ in pairs), sum(n for _, n in pairs), pairs)


def git(*args: str, cwd: Path) -> str:
    """Stdout of a git command in `cwd`."""
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def snapshot(
    name: str, dest: Path, *, source: Path | None = None, pin: tuple[str, str] | None = None
) -> Path:
    """A private clone of a pinned repo at `dest` (test runs write files, so never the cache)."""
    url, commit = pin or PINNED[name]
    if not (dest / ".git").exists():
        cached = source or CACHE / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        origin = str(cached) if (cached / ".git").exists() else url
        git("clone", "-q", "--no-hardlinks", origin, str(dest), cwd=dest.parent)
    try:
        git("cat-file", "-e", commit + "^{commit}", cwd=dest)
    except subprocess.CalledProcessError:
        git("fetch", "-q", url, commit, cwd=dest)
    git("checkout", "-q", "--detach", "--force", commit, cwd=dest)
    return dest


def write_result(path: Path, payload: dict[str, Any]) -> None:
    """Write a benchmark result with the date and the AXIOM commit that produced it."""
    payload = {
        "date": datetime.date.today().isoformat(),
        "axiom_commit": git("rev-parse", "--short", "HEAD", cwd=ROOT),
        **payload,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=1) + "\n", encoding="utf-8")
