# Load a GNN checkpoint and score a graph; returns None (no-op) when anything is missing.
from __future__ import annotations

import logging
from pathlib import Path

from axiom.ml.features import VOCAB, F, node_features
from axiom.services.gnn_service import IntentGraph

logger = logging.getLogger(__name__)


def predict(graph: IntentGraph, weights_path: str | Path) -> dict[str, float] | None:
    """node_id -> risk in (0,1), or None if torch/file is missing or the schema mismatches."""
    try:
        import torch
    except ImportError:
        return None
    path = Path(weights_path)
    if not path.is_file():
        return None
    from axiom.ml.model import RiskGNN

    ckpt = torch.load(path, map_location="cpu", weights_only=True)
    if ckpt.get("vocab") != VOCAB or ckpt.get("in_dim") != F:
        logger.warning("GNN checkpoint feature schema mismatch; ignoring %s", path)
        return None
    ids, x, ei = node_features(graph)
    if not ids:
        return {}
    model = RiskGNN(F, int(ckpt.get("hidden", 128)))
    model.load_state_dict(ckpt["state_dict"])
    model.eval()
    with torch.no_grad():
        out = model(torch.from_numpy(x), torch.from_numpy(ei))
    return dict(zip(ids, out.tolist(), strict=True))
