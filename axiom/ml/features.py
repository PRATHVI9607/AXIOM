# Numpy node features + edge index for the experimental GNN (no torch needed).
"""Feature layout (F = len(SIGNALS) + 4 + len(LANGS) + 1):

``[signal one-hot | log1p(loc) | log1p(branches) | log1p(fan_in) | log1p(fan_out) |
language one-hot (+ "other") | is_test]``
"""

from __future__ import annotations

import numpy as np
from numpy.typing import NDArray

from axiom.services.gnn_service import _SIGNAL_DEFS, IntentGraph

SIGNALS: list[str] = sorted({n.removesuffix("_js") for n, *_ in _SIGNAL_DEFS})
LANGS: list[str] = ["python", "javascript", "typescript", "go", "cpp", "rust", "java", "c", "other"]
_NUM = ("loc", "branches", "fan_in", "fan_out")
VOCAB: list[str] = [*SIGNALS, *_NUM, *LANGS, "test"]
F: int = len(VOCAB)


def node_features(
    graph: IntentGraph,
) -> tuple[list[str], NDArray[np.float32], NDArray[np.int64]]:
    """Return (node ids, X [N,F] float32, edge_index [2,E] int64 caller->callee)."""
    ids = list(graph.nodes)
    pos = {nid: i for i, nid in enumerate(ids)}
    x = np.zeros((len(ids), F), np.float32)
    sig_at = {s: i for i, s in enumerate(SIGNALS)}
    lang_at = {lang: len(SIGNALS) + len(_NUM) + i for i, lang in enumerate(LANGS)}
    for i, nid in enumerate(ids):
        node = graph.nodes[nid]
        f = node.features
        for s in f.get("signals", []):
            if s in sig_at:
                x[i, sig_at[s]] = 1.0
        for k, name in enumerate(_NUM):
            x[i, len(SIGNALS) + k] = np.log1p(max(float(f.get(name, 0) or 0), 0.0))
        x[i, lang_at.get(node.language, lang_at["other"])] = 1.0
        x[i, F - 1] = 1.0 if f.get("test") else 0.0
    pairs = [
        (pos[e.source], pos[e.target])
        for e in graph.call_edges()
        if e.source in pos and e.target in pos
    ]
    ei = np.array(pairs, np.int64).reshape(-1, 2).T.copy()
    return ids, x, ei
