"""Experimental GNN: features (no torch), model shapes/grads, inference guard, hook, dry-run."""

import importlib.util
from pathlib import Path

import numpy as np
import pytest

from axiom.ml.features import VOCAB, F, node_features
from axiom.services.gnn_service import GraphEdge, GraphNode, IntentGraph


def toy() -> IntentGraph:
    g = IntentGraph()
    for i, (sig, lang) in enumerate([(["eval_call"], "python"), ([], "go"), ([], "weird")]):
        g.nodes[f"n{i}"] = GraphNode(
            f"n{i}", f"f{i}", lang, "a.py", 1, 9, 0.2,
            {"signals": sig, "loc": 9, "branches": 2, "fan_in": i, "fan_out": 1, "test": i == 2},
        )  # fmt: skip
    g.edges += [GraphEdge("n0", "n1", "CALLS", 1.0), GraphEdge("n1", "n2", "CALLS", 1.0)]
    return g


def test_features_shape_and_determinism():
    ids, x, ei = node_features(toy())
    ids2, x2, ei2 = node_features(toy())
    assert ids == ids2 == ["n0", "n1", "n2"]
    assert x.shape == (3, F) and x.dtype == np.float32 and len(VOCAB) == F
    assert ei.shape == (2, 2) and ei.dtype == np.int64
    assert np.array_equal(x, x2) and np.array_equal(ei, ei2)
    assert x[0, VOCAB.index("eval_call")] == 1 and x[1, VOCAB.index("eval_call")] == 0
    assert x[2, VOCAB.index("other")] == 1 and x[2, F - 1] == 1  # unknown language, test flag


def test_features_empty_graph():
    ids, x, ei = node_features(IntentGraph())
    assert ids == [] and x.shape == (0, F) and ei.shape == (2, 0)


def test_model_forward_and_grads():
    torch = pytest.importorskip("torch")
    from axiom.ml.model import RiskGNN

    _, x, ei = node_features(toy())
    m = RiskGNN(F, hidden=16)
    out = m(torch.from_numpy(x), torch.from_numpy(ei))
    assert out.shape == (3,) and bool(((out > 0) & (out < 1)).all())
    out.sum().backward()
    assert all(p.grad is not None and torch.isfinite(p.grad).all() for p in m.parameters())


def save_ckpt(path, vocab=None):
    import torch

    from axiom.ml.model import RiskGNN

    torch.manual_seed(1)
    m = RiskGNN(F, hidden=16)
    torch.save(
        {"state_dict": m.state_dict(), "vocab": vocab or VOCAB, "in_dim": F, "hidden": 16,
         "metrics": {}},
        path,
    )  # fmt: skip


def test_predict_noop_cases(tmp_path):
    pytest.importorskip("torch")
    from axiom.ml.infer import predict

    assert predict(toy(), tmp_path / "missing.pt") is None
    bad = tmp_path / "bad.pt"
    save_ckpt(bad, vocab=["x"])
    assert predict(toy(), bad) is None
    good = tmp_path / "ok.pt"
    save_ckpt(good)
    out = predict(toy(), good)
    assert out is not None and set(out) == {"n0", "n1", "n2"}
    assert all(0 < v < 1 for v in out.values())


SRC = "import os\n\ndef run(x):\n    os.system(x)\n\ndef main(a):\n    run(a)\n"


def _build(monkeypatch, weights):
    from axiom.core import config
    from axiom.services.ast_service import ASTParser
    from axiom.services.gnn_service import GNNEngine

    monkeypatch.setenv("AXIOM_GNN_WEIGHTS", weights)
    config.get_settings.cache_clear()
    try:
        fns = ASTParser().parse_file("a.py", SRC)
        return GNNEngine().build_graph(fns)
    finally:
        monkeypatch.delenv("AXIOM_GNN_WEIGHTS")
        config.get_settings.cache_clear()


def test_hook_off_and_on_scores_unchanged(tmp_path, monkeypatch):
    pytest.importorskip("torch")
    off = _build(monkeypatch, "")
    assert all("gnn_risk" not in n.features for n in off.nodes.values())
    ck = tmp_path / "m.pt"
    save_ckpt(ck)
    on = _build(monkeypatch, str(ck))
    assert all("gnn_risk" in n.features for n in on.nodes.values())
    for nid, n in off.nodes.items():
        assert on.nodes[nid].risk_score == n.risk_score
        assert {k: v for k, v in on.nodes[nid].features.items() if k != "gnn_risk"} == n.features


def test_hook_broken_checkpoint_is_ignored(tmp_path, monkeypatch):
    pytest.importorskip("torch")
    bad = tmp_path / "junk.pt"
    bad.write_bytes(b"not a checkpoint")
    g = _build(monkeypatch, str(bad))
    assert g.nodes and all("gnn_risk" not in n.features for n in g.nodes.values())


def test_train_dry_run(capsys):
    pytest.importorskip("torch")
    spec = importlib.util.spec_from_file_location(
        "train_gnn", Path(__file__).resolve().parents[2] / "scripts" / "train_gnn.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.main(["--dry-run"]) == 0
    assert "saved" in capsys.readouterr().out
