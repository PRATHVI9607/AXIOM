# Shared helpers of the accuracy benchmarks: intervals, pinned checkouts, result files.
"""Used by scripts/eval_*.py. Nothing here reuses AXIOM's own analysis code."""

from __future__ import annotations

import datetime
import json
import math
import subprocess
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


def ci(k: int, n: int, rounds: int = 4000) -> tuple[float, float]:
    """95% interval of the proportion k/n: bootstrap, or Wilson when every outcome is equal
    (a bootstrap of identical outcomes collapses to a point and claims certainty)."""
    if n <= 0:
        return 0.0, 1.0
    p = k / n
    if 0 < k < n:
        draws = np.random.default_rng(0).binomial(n, p, rounds) / n
        lo, hi = np.quantile(draws, [0.025, 0.975])
        return float(lo), float(hi)
    z = 1.96
    mid = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return max(0.0, mid - half), min(1.0, mid + half)


def proportion(k: int, n: int) -> dict[str, Any]:
    """{value, lo, hi, k, n}; value is None when there is nothing to measure."""
    lo, hi = ci(k, n)
    return {"value": k / n if n else None, "lo": lo, "hi": hi, "k": k, "n": n}


def git(*args: str, cwd: Path) -> str:
    """Stdout of a git command in `cwd`."""
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def snapshot(name: str, dest: Path, *, source: Path | None = None) -> Path:
    """A private clone of a pinned repo at `dest` (test runs write files, so never the cache)."""
    url, commit = PINNED[name]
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
