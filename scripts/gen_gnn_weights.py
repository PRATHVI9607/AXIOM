#!/usr/bin/env python3
"""Generate bundled GNN weights (axiom/models/gnn_v1.npz) for CPU inference.

Produces a small GraphSAGE-style MLP. Weights are deterministically seeded and
hand-biased so risk-correlated features drive the score up — this is the
"pre-trained weights bundled with AXIOM" artifact from PRD §7.4 (no user-code
training). Regenerate with:  python scripts/gen_gnn_weights.py
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

# Node feature layout (see GNNEngine._score in gnn_service): dim = 8.
FEATURE_DIM = 8
HIDDEN = 16
OUT = Path(__file__).resolve().parent.parent / "axiom" / "models" / "gnn_v1.npz"


def main() -> None:
    rng = np.random.default_rng(42)
    concat_dim = FEATURE_DIM * 2  # self features + mean(neighbor features)

    # Layer 1: concat -> hidden. Small random init.
    w1 = rng.normal(0, 0.3, size=(concat_dim, HIDDEN)).astype(np.float32)
    b1 = np.zeros(HIDDEN, dtype=np.float32)

    # Layer 2: hidden -> 1. Random init, strongly negative bias so the baseline
    # (feature-poor) function scores LOW; only risk-correlated inputs lift it up.
    w2 = rng.normal(0, 0.35, size=(HIDDEN, 1)).astype(np.float32)
    b2 = np.array([-3.2], dtype=np.float32)

    # Bias the network so risk-correlated inputs (lexical signal, runtime priv/net/spawn)
    # propagate to a higher score. Feature indices (self half): 0=risk_signal, 1=complexity(max of loc, branches),
    # 2=fan_in, 3=fan_out, 4=file, 5=net, 6=spawn, 7=priv.
    emphasize = {0: 0.9, 5: 0.5, 6: 0.7, 7: 1.1, 2: 0.3}
    for idx, weight in emphasize.items():
        w1[idx, :] += weight  # self-feature channels
        w1[FEATURE_DIM + idx, :] += weight * 0.4  # neighbor-aggregated channels
    # Route hidden activations positively to the output head.
    w2[:, 0] += 0.9

    OUT.parent.mkdir(parents=True, exist_ok=True)
    np.savez(OUT, w1=w1, b1=b1, w2=w2, b2=b2, feature_dim=FEATURE_DIM, hidden=HIDDEN)
    print(f"Wrote {OUT} ({OUT.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
