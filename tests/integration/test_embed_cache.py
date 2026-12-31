"""Embedding cache and a not-yet-pulled model, against a fake Ollama (CLI, worker and API)."""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
from pathlib import Path

import httpx
import numpy as np
import pytest

from axiom import cli
from axiom.core.config import get_settings
from axiom.services import embed_cache, embed_service
from axiom.services.ast_service import ASTParser
from axiom.services.embed_service import Embedder
from axiom.services.gnn_service import get_gnn, semantic_edges
from axiom.services.vector_store import VectorStore
from axiom.workers.analysis_worker import AnalysisWorker

SOURCE = """def send_invoice_email(customer):
    return smtp.send(customer.email)


def parse_config_file(path):
    return yaml.safe_load(open(path))
"""
HINT = "ollama pull qwen3-embedding:0.6b"


class FakeOllama:
    """Answers /api/embed; ``missing`` mimics a model that was never pulled."""

    def __init__(self) -> None:
        self.inputs: list[str] = []
        self.missing = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if self.missing:
            return httpx.Response(404, json={"error": f"model '{body['model']}' not found"})
        self.inputs += body["input"]
        return httpx.Response(200, json={"embeddings": [[1.0, 0.0]] * len(body["input"])})

    @property
    def documents(self) -> list[str]:
        return [t for t in self.inputs if t.startswith("You are analyzing")]


@pytest.fixture
def ollama(monkeypatch, set_env):
    fake = FakeOllama()
    set_env(AXIOM_EMBED_PROVIDER="ollama")

    def client(self):
        if self._client is None:
            self._client = httpx.AsyncClient(transport=httpx.MockTransport(fake))
        return self._client

    monkeypatch.setattr(Embedder, "_client_", client)
    return fake


@pytest.fixture
def repo(tmp_path):
    root = tmp_path.resolve()
    (root / "app.py").write_text(SOURCE)
    return root


def _search(repo, capsys):
    assert cli.main(["search", "send email", "--path", str(repo)]) == 0
    return capsys.readouterr()


def test_second_cli_run_embeds_only_the_query(repo, ollama, capsys):
    first = _search(repo, capsys)
    assert len(ollama.documents) == 2
    ollama.inputs.clear()
    assert _search(repo, capsys).out == first.out
    assert len(ollama.inputs) == 1 and ollama.documents == []

    (repo / "app.py").write_text(SOURCE.replace("smtp.send", "mail.post"))
    ollama.inputs.clear()
    _search(repo, capsys)
    assert len(ollama.documents) == 1  # only the edited function


def test_model_change_misses_the_cache(repo, ollama, capsys, set_env):
    _search(repo, capsys)
    set_env(AXIOM_OLLAMA_MODEL="nomic-embed-text")
    ollama.inputs.clear()
    _search(repo, capsys)
    assert len([t for t in ollama.inputs if t.startswith("search_document: ")]) == 2


def test_cli_reuses_what_the_server_embedded(repo, ollama, capsys):
    worker = AnalysisWorker()
    worker.embedder, worker.store = Embedder(), VectorStore(memory_only=True)
    paths = [str(repo / "app.py")]
    asyncio.run(worker.analyze_paths("shared", paths, root=str(repo), full=True))
    assert len(ollama.documents) == 2
    ollama.inputs.clear()
    _search(repo, capsys)
    assert ollama.documents == []


def test_cache_is_capped_and_survives_damage(repo, ollama, capsys, monkeypatch):
    cache = get_settings().embed_cache_path
    _search(repo, capsys)
    entries = sorted(cache.glob("*/*"))
    assert len(entries) == 2 and not list(cache.glob("*/*.tmp"))
    entries[0].write_bytes(b"abc")  # not a float32 vector: ignored and rewritten
    ollama.inputs.clear()
    _search(repo, capsys)
    assert len(ollama.documents) == 1 and len(entries[0].read_bytes()) == 8

    monkeypatch.setattr(embed_service.scan_cache.prune, "__defaults__", (8,))
    embedder = Embedder()
    asyncio.run(embedder.embed_batch_with_source(["another"]))
    assert len(list(cache.glob("*/*"))) == 1


def test_queries_are_not_cached(ollama):
    embedder = Embedder()
    asyncio.run(embedder.embed_query("secret question"))
    assert list(get_settings().embed_cache_path.glob("*/*")) == []


def test_unwritable_cache_does_not_break_embedding(ollama, tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("")
    assert embed_cache.store(blocker, "tag", [("t", [1.0])]) == 0


def test_embedded_text_does_not_depend_on_callers():
    """Regression: a re-index after the graph was built embedded a different text."""
    fn = ASTParser().parse_file("/p/a.py", SOURCE)[0]
    for url in ("http://127.0.0.1:11434", "http://remote.example:11434"):
        embedder = Embedder(get_settings().model_copy(update={"ollama_url": url}))
        fn.called_by = []
        before = embedder.build_input(fn)
        fn.called_by = ["main"]
        assert embedder.build_input(fn) == before and fn.called_by == ["main"]


# ── model not pulled ─────────────────────────────────
def test_cli_names_the_pull_command(repo, ollama, capsys):
    ollama.missing = True
    out = _search(repo, capsys)
    assert HINT in out.err and "send_invoice_email" in out.out


def test_analysis_and_search_api_with_a_missing_model(
    repo, ollama, caplog, client, make_user, make_project, worker
):
    ollama.missing = True
    real = AnalysisWorker()
    real.embedder, real.store = Embedder(), VectorStore(memory_only=True)
    with caplog.at_level(logging.WARNING, logger="axiom.services.embed_service"):
        graph, functions = asyncio.run(
            real.analyze_paths("nomodel", [str(repo / "app.py")], root=str(repo), full=True)
        )
    assert len(graph.nodes) == 2
    lines = [r.getMessage() for r in caplog.records if r.name == "axiom.services.embed_service"]
    assert len(lines) == 1 and HINT in lines[0]

    _, headers = make_user()
    pid = make_project(headers)
    worker.graphs[pid] = get_gnn().build_graph(functions)
    worker.functions[pid] = functions
    worker.embedder, worker.store = Embedder(), VectorStore(memory_only=True)
    body = client.get(f"/api/v1/search/{pid}?q=email", headers=headers).json()
    assert body["semantic"] is False and HINT in body["hint"] and body["results"]


def test_cached_probe_does_not_hide_an_outage(repo, ollama, monkeypatch):
    """Regression: the "is the provider back?" probe was answered from the cache while down."""
    worker = AnalysisWorker()
    worker.embedder, worker.store = Embedder(), VectorStore(memory_only=True)
    asyncio.run(worker.embedder.embed_with_source("probe"))  # as cached by an earlier outage
    ollama.missing = True
    args = ("down", [str(repo / "app.py")])
    asyncio.run(worker.analyze_paths(*args, root=str(repo)))
    hashed: list[str] = []
    monkeypatch.setattr(worker.embedder, "build_input", lambda f: hashed.append(f.id) or "x")
    worker.embedder._degraded_until = 0.0
    asyncio.run(worker.analyze_paths(*args, root=str(repo)))
    assert hashed == []


# ── SIMILAR-edge thresholds ──────────────────────────
def test_threshold_table_matches_the_calibration():
    path = Path(__file__).parents[2] / "eval" / "embed" / "thresholds.json"
    calibrated = json.loads(path.read_text())
    table = {
        (model, mode): row["threshold"]
        for mode in ("source", "descriptor")
        for model, row in calibrated[mode].items()
    }
    assert table == embed_service.SIMILAR_THRESHOLDS


@pytest.mark.parametrize(
    "env,expected",
    [
        ({"AXIOM_OLLAMA_MODEL": "nomic-embed-text:latest"}, ("nomic-embed-text", "source")),
        ({"AXIOM_OLLAMA_URL": "http://gpu.example:11434"}, ("qwen3-embedding:0.6b", "descriptor")),
        ({"AXIOM_OLLAMA_MODEL": "qwen3-embedding:8b"}, None),
        ({"AXIOM_EMBED_PROVIDER": "openai"}, None),
    ],
)
def test_threshold_is_per_model_and_input_form(set_env, env, expected):
    set_env(**{"AXIOM_EMBED_PROVIDER": "ollama", **env})
    want = embed_service.SIMILAR_THRESHOLDS[expected] if expected else None
    assert Embedder().similar_threshold == want


def test_uncalibrated_model_keeps_nearest_neighbours_and_warns(repo, ollama, set_env, caplog):
    set_env(AXIOM_OLLAMA_MODEL="other-model", AXIOM_SEMANTIC_EDGES="1")
    worker = AnalysisWorker()
    worker.embedder, worker.store = Embedder(), VectorStore(memory_only=True)
    with caplog.at_level(logging.WARNING, logger="axiom.workers.analysis_worker"):
        graph, _ = asyncio.run(
            worker.analyze_paths("unk", [str(repo / "app.py")], root=str(repo), full=True)
        )
    assert [e.type for e in graph.edges] == ["SEMANTICALLY_SIMILAR"]
    assert "No calibrated similarity threshold" in caplog.text


@pytest.mark.parametrize("model,linked", [("qwen3-embedding:0.6b", False), ("other-model", True)])
def test_the_worker_applies_the_model_table(repo, ollama, set_env, monkeypatch, model, linked):
    """Cosine 0.92 is under qwen3's cut-off; an uncalibrated model has none (top-k bounds it)."""
    set_env(AXIOM_OLLAMA_MODEL=model, AXIOM_SEMANTIC_EDGES="1")
    vectors = iter([[1.0, 0.0], [0.92, 0.3919]])

    async def embed(self, texts):
        return [next(vectors) for _ in texts]

    monkeypatch.setattr(Embedder, "_embed_ollama", embed)
    worker = AnalysisWorker()
    worker.embedder, worker.store = Embedder(), VectorStore(memory_only=True)
    graph, _ = asyncio.run(
        worker.analyze_paths(model, [str(repo / "app.py")], root=str(repo), full=True)
    )
    assert bool([e for e in graph.edges if e.type == "SEMANTICALLY_SIMILAR"]) is linked


def test_edges_are_bounded_even_without_a_cut_off():
    """The cut-off has no default: every caller says which one, and top-k always bounds."""
    assert (
        inspect.signature(semantic_edges).parameters["threshold"].default is inspect.Parameter.empty
    )
    n = 50
    edges = semantic_edges([f"{i:02d}" for i in range(n)], np.ones((n, 4)), None)
    assert 0 < len(edges) <= 3 * n
