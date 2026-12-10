# Train the experimental RiskGNN on the eval corpus (split by repo); --dry-run is a smoke test.
"""Train RiskGNN: label = function lies within the corpus ground-truth window of a vuln line."""

from __future__ import annotations

import argparse
import importlib.util
import sys
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from axiom.ml.features import VOCAB, F, node_features  # noqa: E402
from axiom.services.gnn_service import GraphEdge, GraphNode, IntentGraph  # noqa: E402

_spec = importlib.util.spec_from_file_location("eval_corpus", ROOT / "scripts" / "eval_corpus.py")
assert _spec and _spec.loader
ev = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ev)

Sample = tuple[Any, Any, Any, Any, Any]  # X, edge_index, y, rule_scores, repo-name


def auc(y: np.ndarray, s: np.ndarray) -> float:
    """Rank-based ROC AUC (0.5 when one class only)."""
    pos = y > 0.5
    if pos.all() or not pos.any():
        return 0.5
    ranks = s.argsort().argsort() + 1.0
    return float((ranks[pos].sum() - pos.sum() * (pos.sum() + 1) / 2) / (pos.sum() * (~pos).sum()))


def pr(y: np.ndarray, pred: np.ndarray) -> tuple[float, float]:
    """(precision, recall) of boolean predictions."""
    tp = float((pred & (y > 0.5)).sum())
    return tp / max(pred.sum(), 1), tp / max((y > 0.5).sum(), 1)


def label_graph(graph: IntentGraph, root: Path, expected: list[dict[str, Any]]) -> np.ndarray:
    """1 if the function span (+- WINDOW) covers any ground-truth vuln line in the same file."""
    y = np.zeros(len(graph.nodes), np.float32)
    for i, n in enumerate(graph.nodes.values()):
        try:
            rel = Path(n.file_path).resolve().relative_to(root).as_posix()
        except ValueError:
            rel = n.file_path
        lo, hi = n.start_line - ev.WINDOW, n.end_line + ev.WINDOW
        y[i] = float(any(e["file"] == rel and lo <= e["line"] <= hi for e in expected))
    return y


def synthetic() -> list[Sample]:
    """One tiny graph where `eval_call` functions are risky (dry-run only)."""
    g = IntentGraph()
    for i in range(12):
        sig = ["eval_call"] if i % 3 == 0 else []
        g.nodes[f"n{i}"] = GraphNode(
            f"n{i}", f"f{i}", "python", "a.py", i, i + 5, 0.8 if sig else 0.1,
            {"signals": sig, "loc": 5 + i, "branches": i % 4, "fan_in": 1, "fan_out": 1},
        )  # fmt: skip
        if i:
            g.edges.append(GraphEdge(f"n{i - 1}", f"n{i}", "CALLS", 1.0))
    _, x, ei = node_features(g)
    y = np.array([float(i % 3 == 0) for i in range(12)], np.float32)
    rule = np.array([n.risk_score for n in g.nodes.values()], np.float32)
    return [(x, ei, y, rule, "synthetic")]


def corpus_samples(corpus: Path, cache: Path) -> list[Sample]:
    """Build a graph + labels per corpus repo (network on first run)."""
    from axiom.cli import load_project

    spec = yaml.safe_load(corpus.read_text(encoding="utf-8"))
    out: list[Sample] = []
    for name, r in spec["repos"].items():
        root = ev.checkout(name, r, cache).resolve()
        _, graph = load_project(root)
        _, x, ei = node_features(graph)
        y = label_graph(graph, root, r.get("expected", []))
        out.append((x, ei, y, np.array([n.risk_score for n in graph.nodes.values()]), name))
    return out


def train(
    samples: list[Sample], epochs: int, hidden: int, lr: float = 1e-3, patience: int = 15
) -> tuple[Any, dict[str, float], list[Sample]]:
    """Fit on train repos, early-stop on val AUC. Returns (model, metrics, val samples)."""
    import torch

    from axiom.ml.model import RiskGNN

    torch.manual_seed(0)
    names = sorted({s[4] for s in samples})
    val_names = {n for i, n in enumerate(names) if i % 3 == 2} or set(names[-1:])
    tr = [s for s in samples if s[4] not in val_names] or samples
    va = [s for s in samples if s[4] in val_names] or samples
    y_all = np.concatenate([s[2] for s in tr])
    pos = max(float(y_all.sum()), 1.0)
    model = RiskGNN(F, hidden)
    loss_fn = torch.nn.BCEWithLogitsLoss(pos_weight=torch.tensor((len(y_all) - pos) / pos))
    opt = torch.optim.Adam(model.parameters(), lr=lr)
    t = lambda a: torch.from_numpy(np.asarray(a))  # noqa: E731
    best, best_state, stale = -1.0, None, 0
    for _ in range(epochs):
        model.train()
        for x, ei, y, _, _ in tr:
            opt.zero_grad()
            loss_fn(model.logits(t(x), t(ei)), t(y)).backward()
            opt.step()
        model.eval()
        with torch.no_grad():
            s = np.concatenate([model(t(x), t(ei)).numpy() for x, ei, *_ in va])
        a = auc(np.concatenate([v[2] for v in va]), s)
        if a > best:
            best, stale = a, 0
            best_state = {k: v.clone() for k, v in model.state_dict().items()}
        else:
            stale += 1
            if stale >= patience:
                break
    if best_state:
        model.load_state_dict(best_state)
    model.eval()
    yv = np.concatenate([v[2] for v in va])
    with torch.no_grad():
        sv = np.concatenate([model(t(x), t(ei)).numpy() for x, ei, *_ in va])
    rule = np.concatenate([v[3] for v in va])
    gp, gr = pr(yv, sv >= 0.5)
    rp, rr = pr(yv, rule >= 0.7)
    metrics = {"val_auc": best, "gnn_precision": gp, "gnn_recall": gr,
               "rule_precision": rp, "rule_recall": rr}  # fmt: skip
    return model, metrics, va


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--corpus", type=Path, default=ROOT / "eval" / "corpus.yaml")
    ap.add_argument("--cache", type=Path, default=Path.home() / ".cache" / "axiom-eval")
    ap.add_argument("--out", type=Path, default=ROOT / "models" / "gnn_v1.pt")
    ap.add_argument("--epochs", type=int, default=200)
    ap.add_argument("--hidden", type=int, default=128)
    ap.add_argument("--dry-run", action="store_true", help="2 epochs on a synthetic graph")
    a = ap.parse_args(argv)
    import torch

    if a.dry_run:
        samples, epochs, hidden = synthetic(), 2, 16
        out = Path(tempfile.mkdtemp()) / "gnn_dry.pt"
    else:
        samples, epochs, hidden, out = corpus_samples(a.corpus, a.cache), a.epochs, a.hidden, a.out
        out.parent.mkdir(parents=True, exist_ok=True)
    model, m, _ = train(samples, epochs, hidden)
    torch.save(
        {"state_dict": model.state_dict(), "vocab": VOCAB, "in_dim": F, "hidden": hidden,
         "metrics": m},
        out,
    )  # fmt: skip
    print(
        f"{'model':10} {'precision':>9} {'recall':>7}   (val repos, threshold: gnn 0.5, rule 0.7)"
    )
    print(f"{'rule':10} {m['rule_precision']:9.2f} {m['rule_recall']:7.2f}")
    print(
        f"{'gnn':10} {m['gnn_precision']:9.2f} {m['gnn_recall']:7.2f}   val AUC {m['val_auc']:.3f}"
    )
    print(f"saved {out}  (use only if recall >= 0.98 and precision >= 0.85)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
