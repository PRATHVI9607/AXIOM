"""Leave-one-repository-out choice of the hybrid-search constants."""

import numpy as np

from axiom.services import search
from scripts import eval_fusion as ev


def test_the_product_setting_ranks_like_the_product():
    dense, lexical = ["a", "b", "c"], ["c", "d"]
    product = [i for i, _ in search.fuse(dense, lexical)]
    for target in product:
        rank = ev.variant_rank(dense, lexical, target, search.RRF_K, search.LEXICAL_WEIGHT, True)
        assert rank == product.index(target) + 1


def test_a_repository_never_takes_part_in_its_own_choice():
    first, second = ev.GRID[0], ev.GRID[1]
    ranks = {repo: {s: np.array([50.0]) for s in ev.GRID} for repo in ("x", "y")}
    ranks["x"][first] = np.array([1.0])  # best on x, so it is what y gets
    ranks["y"][second] = np.array([1.0])
    ranks["y"][first] = np.array([9.0])
    held, _ = ev.held_out(ranks)
    assert held.tolist() == [ranks["x"][second][0], 9.0]
