#!/usr/bin/env python3
"""Pick the hybrid-search constants with one repository held out at a time (eval/embed/README.md).

Usage: PYTHONPATH=$PWD python scripts/eval_fusion.py [--cache DIR]
Reads the vectors scripts/eval_embed.py cached; needs no Ollama.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from itertools import product
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import eval_embed as ev  # noqa: E402

from axiom.core.config import get_settings  # noqa: E402
from axiom.services import search  # noqa: E402

# (RRF_K, LEXICAL_WEIGHT, best embedding hit stays first)
GRID = tuple(product((10, 60), (0.2, 0.5, 1.0), (True, False)))


def variant_rank(
    dense: list[str], lexical: list[str], target: str, k: int, w: float, pin: bool
) -> int:
    """1-based rank of ``target`` under one setting; a large number if neither list has it."""
    fused: dict[str, float] = {}
    for ranking, weight in ((dense, 1.0), (lexical, w)):
        for position, key in enumerate(ranking[: search.POOL], 1):
            fused[key] = fused.get(key, 0.0) + weight / (k + position)
    if pin and dense:
        fused[dense[0]] = float("inf")
    order = sorted(fused, key=lambda key: -fused[key])
    return order.index(target) + 1 if target in order else 10**9


def rr(ranks: np.ndarray) -> np.ndarray:
    """Reciprocal rank, 0 beyond 10."""
    return np.where(ranks <= 10, 1 / ranks, 0.0)


def held_out(
    ranks: dict[str, dict[tuple[int, float, bool], np.ndarray]],
) -> tuple[np.ndarray, list[str]]:
    """Each repository ranked with the setting whose MRR is best on all the others."""
    out, notes = [], []
    for repo in ranks:
        others = [r for r in ranks if r != repo]
        best = max(
            GRID, key=lambda s: float(rr(np.concatenate([ranks[o][s] for o in others])).mean())
        )
        out.append(ranks[repo][best])
        notes.append(f"{repo} held out: k={best[0]} weight={best[1]} pin={best[2]}")
    return np.concatenate(out), notes


async def load(
    cache: Path,
) -> tuple[dict[str, dict[tuple[int, float, bool], np.ndarray]], np.ndarray]:
    """Target ranks per repository and setting, and of the embedding alone."""
    ranks: dict[str, dict[tuple[int, float, bool], np.ndarray]] = {}
    alone: list[int] = []
    for name in ev.REPOS:
        repo = ev.load_repo(name, cache)
        embedder = ev.embedder_for(get_settings().ollama_model)
        vectors = cache / "embed-vectors"
        d = await ev.embed(embedder, [embedder.build_input(f) for f in repo.pool], vectors)
        q = await ev.embed(embedder, [x for x, _ in repo.pairs], vectors, query=True)
        await embedder.aclose()
        ids = [f.id for f in repo.pool]
        order = np.argsort(-(q @ d.T), axis=1, kind="stable")[:, : search.POOL]
        rows: dict[tuple[int, float, bool], list[int]] = {s: [] for s in GRID}
        for (query, target), row in zip(repo.pairs, order, strict=True):
            dense = [ids[i] for i in row]
            lexical = [i for i, _ in search.bm25(repo.pool, query)]
            for setting in GRID:
                rows[setting].append(variant_rank(dense, lexical, ids[target], *setting))
            alone.append(dense.index(ids[target]) + 1 if ids[target] in dense else 10**9)
        ranks[name] = {s: np.asarray(v, dtype=np.float64) for s, v in rows.items()}
    return ranks, np.asarray(alone, dtype=np.float64)


def main() -> None:
    """Print the chosen settings and the held-out change against the embedding alone."""
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--cache", type=Path, default=Path.home() / ".cache" / "axiom-eval")
    ranks, alone = asyncio.run(load(ap.parse_args().cache))
    hybrid, notes = held_out(ranks)
    print("\n".join(notes))
    for name, metric in (
        ("MRR@10", rr),
        ("R@1", lambda k: (k <= 1) * 1.0),
        ("R@10", lambda k: (k <= 10) * 1.0),
    ):
        diff = metric(hybrid) - metric(alone)
        print(
            f"{name} held-out {metric(hybrid).mean():.4f} change {diff.mean():+.4f} {ev._ci(diff)}"
        )


if __name__ == "__main__":
    main()
